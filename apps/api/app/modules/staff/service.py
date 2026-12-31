"""Staff accounts: an admin invites a BDC agent (#721, plan D16.1, Cesar 2026-12-17).

- create: an admin posts the agent's name, email and language. The account is made with a
  password nobody knows (a fresh Argon2 hash of a random value, thrown away: a login takes the
  same time as for any account and no password verifies), one `staff_invites` row and one audit
  row, in one commit. Then one email carries a link, `<PANEL_INVITE_URL>#token=<token>`: the
  token is 256 random bits, in the fragment so no server log or Referer holds it, and only its
  SHA-256 digest is stored (as a refresh token's). A failed send is logged and the records stand.
- accept: the public route spends the token, sets the password the agent chose, revokes every
  session of the account and audits it. Every problem with the token is one 400 invalid_invite.
- resend: replaces the agent's pending or expired invite with a new one (the old link dies).
  At most STAFF_INVITE_DAILY_LIMIT invites per agent per 24 hours, counted in the database: the
  email account is shared with the password reset codes.

- deactivate / reactivate (#722): one transaction each. A deactivation suspends the agent, ends
  every session (the access tokens fail at the next request, the refresh tokens at once, the
  login answers 403 account_suspended) and revokes the open invite, so the link dies. A
  reactivation makes the account active again with a new temporary password (#885): neither the
  password from before nor a session comes back. Both are audited.

- temporary passwords (#856, Cesar 2026-12-23): the panel's way to make an agent. The admin
  types the agent's password; nothing is emailed and PANEL_INVITE_URL is not needed.
  create_with_temporary_password makes the account; set_temporary_password replaces an agent's
  password, ends every session of theirs and removes their unaccepted invites (the link dies,
  and the agent is from then on an account with a password, not one "invited, never accepted").
  reactivate does what set_temporary_password does and turns the account on. In all three
  the password works for TEMPORARY_PASSWORD_TTL, and until the agent chooses their
  own (POST /v1/auth/password/change) their sessions reach nothing else
  (auth.dependencies.get_current_user, from the account's row on every request).

Whoever a request names is first read with no lock, and refused there when they are no agent: only
an agent's row is ever asked for (_lock_agent says why; a re-send does the same, #952).

Lock order, for every writer of an invite: the agent's users row first (get_for_update), then
the agent's staff_invites rows. The accept finds the invite by digest without a lock, locks the
user, then reads the invite again FOR UPDATE. A status change takes the users row FOR NO KEY
UPDATE (get_for_status_change), then the agent's token families, then the invite rows: a token
refresh in flight, which holds its family and then inserts a row that references the user, is
not made to wait for the row, so the two cannot deadlock (PR #784).

Logs and audit rows carry ids, states and times only: never the email, the names, the token,
the link, a password or a hash.
"""

import asyncio
import logging
import math
import secrets
import uuid
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import NoReturn

from sqlalchemy import CompoundSelect, except_
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.email_layout import SenderIdentity
from app.errors import ForbiddenError, NotFoundError
from app.integrations.email import EmailSender, EmailUnavailableError
from app.modules.audit.service import AuditService
from app.modules.audit.types import (
    AuditAction,
    AuditEntity,
    AuditEntityType,
    AuditValue,
    Operator,
    OperatorNotAdminError,
    timestamp,
)
from app.modules.auth import security
from app.modules.auth.errors import (
    PasswordTooShortError,
    SamePasswordError,
    check_new_password_length,
)
from app.modules.auth.service import revoke_all_sessions
from app.modules.staff.email_copy import staff_invite_email
from app.modules.staff.errors import (
    AgentAlreadyActiveError,
    AgentAlreadyInactiveError,
    AgentInactiveError,
    InvalidInviteError,
    InviteNotPendingError,
    InvitesUnavailableError,
    PermissionRequiredError,
)
from app.modules.staff.models import StaffInvite
from app.modules.staff.repository import StaffInviteRepository, StaffPermissionRepository
from app.modules.staff.schemas import (
    AgentCreatedOut,
    AgentIn,
    AgentReactivateIn,
    InviteOut,
    InviteResentOut,
    InviteState,
    StaffMeOut,
    TeamListOut,
    TeamMemberOut,
    TemporaryAgentIn,
)
from app.modules.staff.types import (
    ALL_PERMISSIONS,
    DEFAULT_AGENT_PERMISSIONS,
    Permission,
    audited_permissions,
    sorted_permissions,
)
from app.modules.users.service import UserService
from app.modules.users.types import (
    PasswordState,
    UserAccount,
    UserCredentials,
    UserRole,
    UserStatus,
    password_state,
)
from app.rate_limit import RateLimitedError

logger = logging.getLogger(__name__)

# The window of STAFF_INVITE_DAILY_LIMIT.
DAILY_WINDOW = timedelta(hours=24)
# How long a temporary password an admin typed works (#856, Cesar 2026-12-23): a rule of the
# feature, fixed in code, not a setting. After it the password signs nobody in and the admin
# sets another.
TEMPORARY_PASSWORD_TTL = timedelta(days=7)


@dataclass(frozen=True)
class StaffConfig:
    panel_invite_url: str | None
    invite_ttl_seconds: int
    invite_daily_limit: int
    password_min_length: int
    sender: SenderIdentity  # the invite email's footer

    @classmethod
    def from_settings(cls, settings: Settings) -> "StaffConfig":
        return cls(
            panel_invite_url=settings.panel_invite_url,
            invite_ttl_seconds=settings.staff_invite_ttl_seconds,
            invite_daily_limit=settings.staff_invite_daily_limit,
            password_min_length=settings.password_min_length,
            sender=SenderIdentity.from_settings(settings),
        )


def invite_state(invite: StaffInvite, now: datetime) -> InviteState:
    if invite.accepted_at is not None:
        return InviteState.ACCEPTED
    if invite.revoked_at is not None:
        return InviteState.REVOKED
    if invite.expires_at <= now:
        return InviteState.EXPIRED
    return InviteState.PENDING


def _invite_out(invite: StaffInvite, now: datetime) -> InviteOut:
    return InviteOut(
        state=invite_state(invite, now),
        sent_at=invite.created_at,
        expires_at=invite.expires_at,
        accepted_at=invite.accepted_at,
    )


def _member_out(
    account: UserAccount,
    status: UserStatus,
    invite: StaffInvite | None,
    now: datetime,
    permissions: frozenset[Permission],
) -> TeamMemberOut:
    return TeamMemberOut(
        id=account.id,
        first_name=account.first_name,
        last_name=account.last_name,
        email=account.email,
        role=UserRole.ADMIN if account.role is UserRole.ADMIN else UserRole.AGENT,
        status=status,
        created_at=account.created_at,
        invite=_invite_out(invite, now) if invite is not None else None,
        password_state=password_state(account, now),
        permissions=sorted_permissions(permissions),
    )


class InviteAcceptanceService:
    """What other modules may ask the staff module about an invited account (ADR 0003: through
    the service, never the repository)."""

    def __init__(self, session: AsyncSession) -> None:
        self._invites = StaffInviteRepository(session)

    async def never_accepted(self, user_ids: Collection[uuid.UUID]) -> set[uuid.UUID]:
        """The accounts among `user_ids` that were invited and never accepted an invite (#722):
        their password is one nobody knows, so they are not a team member yet. An account with no
        invite (made by the CLI) or with an accepted one is not among them."""
        return await self._invites.never_accepted(user_ids)

    @staticmethod
    def never_accepted_ids() -> CompoundSelect[uuid.UUID]:
        """The same accounts, all of them, as a statement for another module's query (#736)."""
        return StaffInviteRepository.never_accepted_ids()


class AgentPermissions:
    """What other modules and scripts may ask the staff module about permissions (ADR 0003:
    through the service, never the repository). Every answer is read from the database now:
    nothing is cached, so a toggle is in force on the next request."""

    def __init__(self, session: AsyncSession) -> None:
        self._permissions = StaffPermissionRepository(session)
        self._audit = AuditService(session)

    async def of(self, account: UserAccount) -> frozenset[Permission]:
        """An admin always has every permission; an agent has the ones stored; anyone else
        has none."""
        if account.role is UserRole.ADMIN:
            return ALL_PERMISSIONS
        if account.role is UserRole.AGENT:
            return await self._permissions.granted(account.id)
        return frozenset()

    async def require(self, account: UserAccount, any_of: frozenset[Permission]) -> None:
        """PermissionRequiredError unless the account holds any of `any_of` now."""
        if any_of.isdisjoint(await self.of(account)):
            logger.info(
                "staff_permission_refused",
                extra={
                    "staff_id": str(account.id),
                    "any_of": [permission.value for permission in sorted_permissions(any_of)],
                },
            )
            raise PermissionRequiredError

    async def current_holder(self, user_id: uuid.UUID, *any_of: Permission) -> UserAccount:
        """The caller of a write, asked again inside its transaction (#909): their account as
        last committed, when they are active staff who hold any of `any_of`; ForbiddenError or
        PermissionRequiredError otherwise, before anything is written.

        A write can wait on a row after the route's check, and the permission can be turned
        off meanwhile. The caller's users row is share-locked until the commit
        (AuditService.current_staff) BEFORE the permissions are read, and turning one off takes
        that row first (set_permission): one under way is waited for and seen, and a later one
        waits for this commit."""
        account = await self._audit.current_staff(user_id)
        if account is None:
            raise ForbiddenError
        await self.require(account, frozenset(any_of))
        return account

    @staticmethod
    def attending_ids(permission: Permission) -> CompoundSelect[uuid.UUID]:
        """Who can do the work this permission opens, as a statement for another module's
        query: every active admin and the active agents it is stored for, less the invitees
        who never accepted (#722). What anyone else holds waits for nobody: the admins' chat
        badge (#736) and their home card of requests (#909) count it."""
        holders = UserService.active_ids_of_role(UserRole.ADMIN).union(
            UserService.active_ids_of_role(UserRole.AGENT).intersect(
                StaffPermissionRepository.ids_granted(permission)
            )
        )
        return except_(holders, InviteAcceptanceService.never_accepted_ids())

    async def attending(self, permission: Permission) -> set[uuid.UUID]:
        """The same people, read now."""
        return await self._permissions.ids_of(self.attending_ids(permission))

    async def grant_defaults(self, user_id: uuid.UUID) -> None:
        """A new agent's starting permissions, in the caller's transaction (the invite that
        makes the account, the staff script). Ones the agent already has are left as they are."""
        await self._permissions.add_missing(user_id, DEFAULT_AGENT_PERMISSIONS, None)


@dataclass(frozen=True)
class _TemporaryPasswordGiven:
    """The agent as stored with the new password, and what the audit row says of it."""

    agent: UserAccount
    before: dict[str, AuditValue]
    after: dict[str, AuditValue]


def _is_agent(account: UserAccount | None) -> bool:
    """Whether an admin may set this account a temporary password (#856), change its status (#722)
    or its permissions (#723) or send its invite again (#721): an agent, active or suspended. An
    admin, a customer, a pro, a deleted account and no account are all the same "no"."""
    return (
        account is not None
        and account.role is UserRole.AGENT
        and account.status in (UserStatus.ACTIVE, UserStatus.SUSPENDED)
    )


class StaffInviteService:
    def __init__(self, session: AsyncSession, config: StaffConfig) -> None:
        self._session = session
        self._config = config
        self._permissions = StaffPermissionRepository(session)
        self._invites = StaffInviteRepository(session)
        self._users = UserService(session)
        self._audit = AuditService(session)

    async def create(
        self, admin: UserAccount, data: AgentIn, sender: EmailSender
    ) -> AgentCreatedOut:
        """The agent's account and invite, committed with their audit row, then the email."""
        url = self._invite_url()
        await self._require_active_admin(admin)
        # A password nobody knows: a real Argon2 hash, so a login against it costs the same.
        password_hash = await asyncio.to_thread(security.hash_password, secrets.token_urlsafe(32))
        account = await self._users.create_user(
            email=data.email,
            password_hash=password_hash,
            role=UserRole.AGENT,
            locale=data.locale,
            first_name=data.first_name,
            last_name=data.last_name,
        )
        # The starting permissions, in the account's own transaction (#723).
        await self._permissions.add_missing(account.id, DEFAULT_AGENT_PERMISSIONS, None)
        invite, token = await self._new_invite(account.id, admin.id)
        try:
            await self._audit.record(
                Operator(user_id=admin.id),
                AuditAction.STAFF_INVITE,
                AuditEntity(AuditEntityType.USER, account.id),
                {},
                {
                    "role": UserRole.AGENT.value,
                    "invite_id": str(invite.id),
                    "expires_at": timestamp(invite.expires_at),
                },
            )
        except OperatorNotAdminError:
            raise ForbiddenError from None
        await self._session.commit()
        logger.info(
            "staff_invite_created",
            extra={"user_id": str(account.id), "invite_id": str(invite.id)},
        )
        sent = await self._send(sender, account.locale, account.email, url, token, invite)
        return AgentCreatedOut(
            id=account.id,
            first_name=data.first_name,
            last_name=data.last_name,
            email=account.email,
            role=UserRole.AGENT,
            status=account.status,
            created_at=account.created_at,
            invite=_invite_out(invite, datetime.now(UTC)),
            invite_email_sent=sent,
        )

    async def resend(
        self, admin: UserAccount, agent_id: uuid.UUID, sender: EmailSender
    ) -> InviteResentOut:
        """Replaces the agent's pending or expired invite with a new one and emails it."""
        url = self._invite_url()
        await self._require_active_admin(admin)
        # No lock: whoever is not an agent is refused before their row is asked for (_lock_agent).
        if not _is_agent(await self._users.get_by_id(agent_id)):
            raise NotFoundError
        # The users row first, then the invite rows.
        credentials = await self._users.get_for_update(agent_id)
        if credentials is None or not _is_agent(credentials.account):
            raise NotFoundError
        agent = credentials.account
        if agent.status is not UserStatus.ACTIVE:
            raise AgentInactiveError
        latest = await self._invites.latest_for_user_for_update(agent.id)
        now = datetime.now(UTC)
        # A revoked latest invite is one a deactivation killed (a re-send makes the next one in
        # the same transaction): an agent reactivated before #885, who never accepted, needs a
        # new link. Since then a reactivation removes such invites and gives a password.
        if latest is None or invite_state(latest, now) is InviteState.ACCEPTED:
            raise InviteNotPendingError
        await self._enforce_daily_limit(agent.id, now)
        await self._invites.revoke(latest.id, now)
        invite, token = await self._new_invite(agent.id, admin.id)
        try:
            await self._audit.record(
                Operator(user_id=admin.id),
                AuditAction.STAFF_INVITE_RESEND,
                AuditEntity(AuditEntityType.USER, agent.id),
                {"invite_id": str(latest.id)},
                {"invite_id": str(invite.id), "expires_at": timestamp(invite.expires_at)},
            )
        except OperatorNotAdminError:
            raise ForbiddenError from None
        await self._session.commit()
        logger.info(
            "staff_invite_resent", extra={"user_id": str(agent.id), "invite_id": str(invite.id)}
        )
        sent = await self._send(sender, agent.locale, agent.email, url, token, invite)
        return InviteResentOut(
            invite=_invite_out(invite, datetime.now(UTC)), invite_email_sent=sent
        )

    async def accept(self, token: str, new_password: str) -> None:
        """Spends the token: sets the password, revokes every session, audits, commits."""
        if len(new_password) < self._config.password_min_length:
            raise PasswordTooShortError
        digest = security.hash_refresh_token(token)
        found = await self._invites.by_digest(digest)
        if found is None:
            self._refuse("unknown", None)
        # The users row first; then the invite again, locked: of two accepts racing, the second
        # waits here and finds the invite spent.
        credentials = await self._users.get_for_update(found.user_id)
        invite = await self._invites.by_digest_for_update(digest)
        if credentials is None or invite is None:
            self._refuse("unknown", found.id)
        now = datetime.now(UTC)
        state = invite_state(invite, now)
        if state is not InviteState.PENDING:
            self._refuse(state.value, invite.id)
        account = credentials.account
        if account.role is not UserRole.AGENT or account.status is not UserStatus.ACTIVE:
            self._refuse("inactive", invite.id)
        password_hash = await asyncio.to_thread(security.hash_password, new_password)
        await self._users.set_own_password(account.id, password_hash)
        if not await self._invites.accept(invite.id, now):
            self._refuse("accepted", invite.id)
        await revoke_all_sessions(self._session, account.id)
        await self._audit.record_staff_action(
            account.id,
            AuditAction.STAFF_INVITE_ACCEPT,
            AuditEntity(AuditEntityType.USER, account.id),
            {"invite_id": str(invite.id)},
            {"accepted_at": timestamp(now)},
        )
        await self._session.commit()
        logger.info(
            "staff_invite_accepted",
            extra={"user_id": str(account.id), "invite_id": str(invite.id)},
        )

    async def create_with_temporary_password(
        self, admin: UserAccount, data: TemporaryAgentIn
    ) -> AgentCreatedOut:
        """The agent's account with the temporary password the admin typed, committed with
        its audit row (#856). No invite and no email: the admin hands the password over. It
        is hashed as every password is, works for TEMPORARY_PASSWORD_TTL, and must be replaced
        at the first sign-in."""
        check_new_password_length(data.temporary_password, self._config.password_min_length)
        # Hashed before the transaction that writes: Argon2 never runs while a row is held.
        password_hash = await asyncio.to_thread(security.hash_password, data.temporary_password)
        await self._require_active_admin(admin)
        expires_at = datetime.now(UTC) + TEMPORARY_PASSWORD_TTL
        account = await self._users.create_user(
            email=data.email,
            password_hash=password_hash,
            role=UserRole.AGENT,
            locale=data.locale,
            first_name=data.first_name,
            last_name=data.last_name,
            temporary_password_until=expires_at,
        )
        # The starting permissions, in the account's own transaction (#723).
        await self._permissions.add_missing(account.id, DEFAULT_AGENT_PERMISSIONS, None)
        try:
            await self._audit.record(
                Operator(user_id=admin.id),
                AuditAction.STAFF_CREATE_TEMPORARY,
                AuditEntity(AuditEntityType.USER, account.id),
                {},
                {
                    "role": UserRole.AGENT.value,
                    "password_state": PasswordState.TEMPORARY.value,
                    "password_expires_at": timestamp(expires_at),
                },
            )
        except OperatorNotAdminError:
            raise ForbiddenError from None
        await self._session.commit()
        logger.info(
            "staff_temporary_account_created",
            extra={"user_id": str(account.id), "admin_id": str(admin.id)},
        )
        return AgentCreatedOut(
            id=account.id,
            first_name=data.first_name,
            last_name=data.last_name,
            email=account.email,
            role=UserRole.AGENT,
            status=account.status,
            created_at=account.created_at,
            invite=None,
            invite_email_sent=False,
        )

    async def set_temporary_password(
        self, admin: UserAccount, agent_id: uuid.UUID, temporary_password: str
    ) -> None:
        """Replaces an agent's password with a temporary one the admin typed, ends every
        session of theirs and removes their unaccepted invites, with one audit row, in one
        transaction (#856). Only an agent's (_lock_agent); a suspended one gets the password and
        stays suspended."""
        check_new_password_length(temporary_password, self._config.password_min_length)
        # Hashed before any row is held.
        password_hash = await asyncio.to_thread(security.hash_password, temporary_password)
        agent = (await self._lock_agent(admin, agent_id)).account
        given = await self._give_temporary_password(agent, password_hash)
        try:
            await self._audit.record(
                Operator(user_id=admin.id),
                AuditAction.STAFF_SET_TEMPORARY_PASSWORD,
                AuditEntity(AuditEntityType.USER, agent.id),
                given.before,
                given.after,
            )
        except OperatorNotAdminError:
            raise ForbiddenError from None
        await self._session.commit()
        logger.info(
            "staff_temporary_password_set",
            extra={"user_id": str(agent.id), "admin_id": str(admin.id)},
        )

    async def deactivate(
        self, admin: UserAccount, agent_id: uuid.UUID, reason: str | None
    ) -> TeamMemberOut:
        """Suspends the agent, ends every session of theirs and kills their open invite link,
        with one audit row, in one transaction."""
        agent = (await self._lock_agent(admin, agent_id)).account
        if agent.status is not UserStatus.ACTIVE:
            raise AgentAlreadyInactiveError
        await self._users.set_status(agent.id, UserStatus.SUSPENDED)
        await revoke_all_sessions(self._session, agent.id)
        revoked = await self._invites.revoke_open_for_user(agent.id, datetime.now(UTC))
        after = {"revoked_invite_id": None if revoked is None else str(revoked)}
        return await self._status_changed(admin, agent, UserStatus.SUSPENDED, reason, {}, after)

    async def reactivate(
        self, admin: UserAccount, agent_id: uuid.UUID, data: AgentReactivateIn
    ) -> TeamMemberOut:
        """Makes a suspended agent active again with a temporary password the admin typed, with
        one audit row, in one transaction (#885). The password the account had does not come
        back, or whoever knew it would be in again: a new one is required, and the same one
        typed again is refused (SamePasswordError)."""
        check_new_password_length(data.temporary_password, self._config.password_min_length)
        # Hashed before any row is held.
        password_hash = await asyncio.to_thread(security.hash_password, data.temporary_password)
        credentials = await self._lock_agent(admin, agent_id)
        if credentials.account.status is not UserStatus.SUSPENDED:
            raise AgentAlreadyActiveError
        # After every refusal above: no answer tells what the password of an active agent is,
        # or of whoever is not one. And with the row held, for one Argon2: a wrong guess turns
        # the agent on, so tries sent together are one wrong guess, not one each.
        if await asyncio.to_thread(
            security.verify_password, credentials.password_hash, data.temporary_password
        ):
            logger.info(
                "staff_reactivation_refused",
                extra={
                    "user_id": str(agent_id),
                    "admin_id": str(admin.id),
                    "reason": "same_password",
                },
            )
            raise SamePasswordError
        await self._users.set_status(agent_id, UserStatus.ACTIVE)
        given = await self._give_temporary_password(credentials.account, password_hash)
        return await self._status_changed(
            admin, given.agent, UserStatus.ACTIVE, data.reason, given.before, given.after
        )

    async def team(self) -> TeamListOut:
        """Every agent and admin, oldest first, each with their latest invite."""
        accounts = await self._users.staff_accounts()
        ids = [account.id for account in accounts]
        latest = await self._invites.latest_for_users(ids)
        granted = await self._permissions.granted_for(ids)
        now = datetime.now(UTC)
        return TeamListOut(
            staff=[
                _member_out(
                    account,
                    account.status,
                    latest.get(account.id),
                    now,
                    ALL_PERMISSIONS
                    if account.role is UserRole.ADMIN
                    else granted.get(account.id, frozenset()),
                )
                for account in accounts
            ]
        )

    async def set_permission(
        self, admin: UserAccount, agent_id: uuid.UUID, permission: Permission, granted: bool
    ) -> TeamMemberOut:
        """Turns one of an agent's permissions on or off, audited with the agent's sorted
        permission set before and after, in one transaction. The same state again changes
        nothing: no row, no audit row. The agent's users row is locked first (the module's lock
        order), so two toggles of one agent, and a deactivation, run one after the other."""
        agent = (await self._lock_agent(admin, agent_id)).account
        before = await self._permissions.granted(agent.id)
        after = before | {permission} if granted else before - {permission}
        if after != before:
            if granted:
                await self._permissions.add_missing(agent.id, [permission], admin.id)
            else:
                await self._permissions.remove(agent.id, permission)
            try:
                await self._audit.record(
                    Operator(user_id=admin.id),
                    AuditAction.STAFF_SET_PERMISSION,
                    AuditEntity(AuditEntityType.USER, agent.id),
                    {"permissions": audited_permissions(before)},
                    {"permissions": audited_permissions(after)},
                )
            except OperatorNotAdminError:
                raise ForbiddenError from None
        now = datetime.now(UTC)
        latest = (await self._invites.latest_for_users([agent.id])).get(agent.id)
        out = _member_out(agent, agent.status, latest, now, after)
        await self._session.commit()
        if after != before:
            logger.info(
                "staff_permission_set",
                extra={
                    "user_id": str(agent.id),
                    "admin_id": str(admin.id),
                    "permission": permission.value,
                    "granted": granted,
                },
            )
        return out

    async def me(self, account: UserAccount) -> StaffMeOut:
        """Who is asking and what they may do (#723), the permissions read now."""
        permissions = await AgentPermissions(self._session).of(account)
        return StaffMeOut(
            id=account.id,
            role=UserRole.ADMIN if account.role is UserRole.ADMIN else UserRole.AGENT,
            permissions=sorted_permissions(permissions),
        )

    # --- helpers ------------------------------------------------------------------------------

    async def _lock_agent(self, admin: UserAccount, agent_id: uuid.UUID) -> UserCredentials:
        """Starts the transaction in which `admin` changes this agent's password, status or
        permissions: the agent as last committed, their row held until the commit.

        Only an agent: an admin (the caller's own account included: the caller was just read
        as an active admin, so their id is never an agent's), a customer, a pro and an unknown
        id are the same 404.

        Who is named is decided twice. First on a plain read, with no lock: whoever is not
        an agent is refused there, their row never asked for. The caller holds their own
        users row FOR SHARE from the admin check on, so asking for another admin's row FOR
        NO KEY UPDATE would wait for that admin's own share lock, and two admins naming each
        other (or one admin naming themselves twice) would wait on each other until Postgres
        ended one: a 500 where the 404 is promised (PR #877). Then, for an agent, under the
        row's lock and read again: an agent promoted or deleted between the two reads is
        refused the same way, and nothing was written.

        The lock order of every writer of a staff account: the agent's users row, then their
        token families, then their invite rows. FOR NO KEY UPDATE, not get_for_update: a token
        refresh in flight holds its family and inserts a row that references this one, and
        under FOR UPDATE the two deadlock (see get_for_status_change)."""
        await self._require_active_admin(admin)
        # No lock: an account that is not an agent is refused before its row is asked for.
        if not _is_agent(await self._users.get_by_id(agent_id)):
            raise NotFoundError
        # The agent's row, held until the commit and read again as last committed.
        credentials = await self._users.get_for_status_change(agent_id)
        if credentials is None or not _is_agent(credentials.account):
            raise NotFoundError
        return credentials

    async def _give_temporary_password(
        self, agent: UserAccount, password_hash: str
    ) -> _TemporaryPasswordGiven:
        """Stores the temporary password of an agent whose row is held (_lock_agent), ends every
        session of theirs and removes the invites they never accepted. The agent's access tokens
        stop at their next request (their session is revoked) and a login in flight on the old
        password finds the hash changed and is refused."""
        now = datetime.now(UTC)
        expires_at = now + TEMPORARY_PASSWORD_TTL
        stored = await self._users.set_temporary_password(agent.id, password_hash, expires_at)
        await revoke_all_sessions(self._session, agent.id)
        removed = await self._invites.remove_never_accepted(agent.id)
        return _TemporaryPasswordGiven(
            agent=stored,
            before={
                "password_state": password_state(agent, now).value,
                "open_invite_id": None if removed.open_id is None else str(removed.open_id),
            },
            after={
                "password_state": PasswordState.TEMPORARY.value,
                "password_expires_at": timestamp(expires_at),
                "removed_invites": removed.count,
            },
        )

    async def _status_changed(
        self,
        admin: UserAccount,
        agent: UserAccount,
        to: UserStatus,
        reason: str | None,
        before: Mapping[str, AuditValue],
        after: Mapping[str, AuditValue],
    ) -> TeamMemberOut:
        """The end of a change of status whose writes are done: one audit row, the commit, and the
        agent as the list shows them now. `before` and `after`: what else the row says."""
        deactivated = to is UserStatus.SUSPENDED
        was = UserStatus.ACTIVE if deactivated else UserStatus.SUSPENDED
        try:
            await self._audit.record(
                Operator(user_id=admin.id, reason=reason),
                AuditAction.STAFF_DEACTIVATE if deactivated else AuditAction.STAFF_REACTIVATE,
                AuditEntity(AuditEntityType.USER, agent.id),
                {"status": was.value, **before},
                {"status": to.value, **after},
            )
        except OperatorNotAdminError:
            raise ForbiddenError from None
        latest = (await self._invites.latest_for_users([agent.id])).get(agent.id)
        granted = await self._permissions.granted(agent.id)
        out = _member_out(agent, to, latest, datetime.now(UTC), granted)
        await self._session.commit()
        logger.info(
            "staff_deactivated" if deactivated else "staff_reactivated",
            extra={"user_id": str(agent.id), "admin_id": str(admin.id)},
        )
        return out

    def _invite_url(self) -> str:
        if self._config.panel_invite_url is None:
            raise InvitesUnavailableError
        return self._config.panel_invite_url

    async def _require_active_admin(self, admin: UserAccount) -> None:
        """Starts the writing transaction with a share-locked read of the committed account: an
        admin suspended or demoted since they signed in is refused, and cannot be before the
        commit (#433 round 2)."""
        if not await self._audit.active_admin(admin.id):
            raise ForbiddenError

    async def _new_invite(
        self, user_id: uuid.UUID, created_by: uuid.UUID
    ) -> tuple[StaffInvite, str]:
        """Inserts an invite and returns it with its raw token, which exists nowhere else."""
        token = secrets.token_urlsafe(32)
        # created_at is the app's clock, not the transaction's: "the latest invite" and the
        # daily count then follow the order the invites were made in, and expires_at is exactly
        # the TTL after it.
        now = datetime.now(UTC)
        invite = await self._invites.add(
            StaffInvite(
                user_id=user_id,
                created_by=created_by,
                token_hash=security.hash_refresh_token(token),
                created_at=now,
                expires_at=now + timedelta(seconds=self._config.invite_ttl_seconds),
            )
        )
        return invite, token

    async def _enforce_daily_limit(self, agent_id: uuid.UUID, now: datetime) -> None:
        """RateLimitedError when STAFF_INVITE_DAILY_LIMIT invites were made for the agent in the
        last 24 hours (the first one counts); Retry-After is the time until the oldest of them
        is 24 hours old."""
        recent = await self._invites.created_since(agent_id, now - DAILY_WINDOW)
        if len(recent) >= self._config.invite_daily_limit:
            oldest = recent[len(recent) - self._config.invite_daily_limit]
            wait = (oldest + DAILY_WINDOW - now).total_seconds()
            logger.warning("staff_invite_daily_cap_reached", extra={"user_id": str(agent_id)})
            raise RateLimitedError(max(1, math.ceil(wait)))

    async def _send(
        self,
        sender: EmailSender,
        locale: str,
        to: str,
        url: str,
        token: str,
        invite: StaffInvite,
    ) -> bool:
        """The invite email, after the commit: once per invite, however often the provider is
        asked. A failure is logged with the invite id and the records stand."""
        content = staff_invite_email(
            locale,
            f"{url}#token={token}",
            self._config.invite_ttl_seconds,
            sender=self._config.sender,
        )
        try:
            await sender.send(
                to,
                content.subject,
                content.text,
                content.html,
                idempotency_key=f"staff_invite:{invite.id}",
            )
        except EmailUnavailableError:
            logger.error("staff_invite_email_unavailable", extra={"invite_id": str(invite.id)})
            return False
        return True

    @staticmethod
    def _refuse(reason: str, invite_id: uuid.UUID | None) -> NoReturn:
        extra: dict[str, str] = {"reason": reason}
        if invite_id is not None:
            extra["invite_id"] = str(invite_id)
        logger.info("staff_invite_refused", extra=extra)
        raise InvalidInviteError
