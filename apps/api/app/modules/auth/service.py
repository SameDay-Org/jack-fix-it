"""Register and login start a session (access + refresh token); refresh rotates it; logout ends it.

A session is a family of refresh tokens: each refresh spends the presented token and issues the
next one. A spent token presented again means it leaked, so its whole family is revoked.

Every access token names its family (`sid`), and a request is refused once that family is
revoked: logout, reuse detection and a password reset end the session's access tokens at the
next request too, not when they expire (#161).

A temporary password (#856: an admin typed it for a BDC agent) signs in like any other until it
expires; after that it is a wrong password, at the login and at the change of password alike.
The account's `password_change_required` says so, and the only thing its sessions may do is
choose a password (change_password), which ends every session and starts a new one.
"""

import asyncio
import hmac
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import NoReturn

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import REFRESH_ROTATION_SECRET_REQUIRED_IN, Settings
from app.integrations.storage import StorageProvider
from app.modules.audit.service import AuditService
from app.modules.audit.types import AuditAction, AuditEntity, AuditEntityType
from app.modules.auth import security
from app.modules.auth.errors import (
    AccountSuspendedError,
    InvalidCredentialsError,
    InvalidRefreshTokenError,
    InvalidTokenError,
    PasswordTooShortError,
    SamePasswordError,
    check_new_password_length,
)
from app.modules.auth.models import RefreshToken
from app.modules.auth.repository import RefreshTokenRepository
from app.modules.auth.schemas import (
    AuthResponse,
    LoginRequest,
    MeUpdateRequest,
    PasswordChangeRequest,
    RegisterRequest,
)
from app.modules.pros.service import ProService
from app.modules.terms.service import TermsService
from app.modules.uploads.schemas import PhotoOut
from app.modules.users.schemas import UserOut
from app.modules.users.service import UserService
from app.modules.users.types import (
    KEEP,
    PasswordState,
    UserAccount,
    UserRole,
    UserStatus,
    password_state,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AuthConfig:
    jwt_secret: str
    access_token_ttl_seconds: int
    refresh_token_ttl_seconds: int
    password_min_length: int
    refresh_rotation_key: str
    refresh_reuse_grace_seconds: int
    # How long a signed URL of the ID photo works (#250).
    photo_url_ttl_seconds: int

    @classmethod
    def from_settings(cls, settings: Settings) -> "AuthConfig":
        # Settings already requires the secret in staging and production. Elsewhere a missing
        # one is a server misconfiguration: a generic, logged 500, never a client error.
        if settings.jwt_secret is None:
            raise RuntimeError("JWT_SECRET is not set; auth endpoints are unavailable")
        if settings.refresh_rotation_secret is not None:
            rotation_key = settings.refresh_rotation_secret.get_secret_value()
        elif settings.app_env in REFRESH_ROTATION_SECRET_REQUIRED_IN:
            # Settings already refuses this; a hand-built Settings must not reach the fallback.
            raise RuntimeError("REFRESH_ROTATION_SECRET is not set")
        else:
            rotation_key = security.DEVELOPMENT_ROTATION_KEY
        return cls(
            jwt_secret=settings.jwt_secret.get_secret_value(),
            access_token_ttl_seconds=settings.access_token_ttl_seconds,
            refresh_token_ttl_seconds=settings.refresh_token_ttl_seconds,
            password_min_length=settings.password_min_length,
            refresh_rotation_key=rotation_key,
            refresh_reuse_grace_seconds=settings.refresh_reuse_grace_seconds,
            photo_url_ttl_seconds=settings.download_url_ttl_seconds,
        )


class AuthService:
    def __init__(
        self,
        session: AsyncSession,
        users: UserService,
        config: AuthConfig,
        storage: StorageProvider,
        terms: TermsService,
    ) -> None:
        self._session = session
        self._users = users
        self._refresh_tokens = RefreshTokenRepository(session)
        self._config = config
        self._terms = terms
        # Called only for an account with an ID photo (#250): the storage is otherwise
        # not needed to sign in.
        self._storage = storage

    def prepare_photo(self, account: UserAccount) -> PhotoOut | None:
        """The ID photo as a signed URL, or None for an account without one (#250).

        The one step of showing an account that can fail: it resolves the storage and signs,
        and a missing or broken storage configuration raises. A path that commits calls it
        before anything becomes durable and presents with the prepared value, so a failure
        never follows a committed rotation, update or verification (#290).
        """
        if account.photo_key is None:
            return None
        ttl = self._config.photo_url_ttl_seconds
        return PhotoOut(
            url=self._storage().presign_get(account.photo_key, ttl),
            expires_at=datetime.now(UTC) + timedelta(seconds=ttl),
        )

    async def terms_required(self, account: UserAccount) -> bool:
        """Whether a legal document in force for the account is not accepted yet (#97). A read:
        a path that commits asks it before its commit, like prepare_photo (#290)."""
        return await self._terms.required(account)

    @staticmethod
    def present(account: UserAccount, photo: PhotoOut | None, terms_required: bool) -> UserOut:
        """The account as the API shows it, with its photo from prepare_photo and
        terms_required from terms_required. Never raises."""
        return UserOut.from_account(account, photo=photo, terms_required=terms_required)

    async def register(self, data: RegisterRequest) -> AuthResponse:
        if len(data.password) < self._config.password_min_length:
            raise PasswordTooShortError
        password_hash = await asyncio.to_thread(security.hash_password, data.password)
        user = await self._users.create_user(
            email=data.email,
            password_hash=password_hash,
            role=data.role,
            locale=data.locale,
            first_name=data.first_name,
            last_name=data.last_name,
        )
        return await self._start_session(user)

    async def update_me(self, user: UserAccount, data: MeUpdateRequest) -> UserOut:
        """Sets the caller's own names, ID card fields and app language and commits, all or
        nothing. A pro's new ID photo also becomes their public profile photo while they have
        none (#250). Logs carry the user id and the field names: never a name, the city, the
        state or the key."""
        sent = data.model_fields_set
        account = await self._users.update_profile(
            user.id,
            first_name=data.first_name,
            last_name=data.last_name,
            home_city=data.home_city if "home_city" in sent else KEEP,
            home_state=data.home_state if "home_state" in sent else KEEP,
            photo_key=data.photo_key if "photo_key" in sent else KEEP,
            locale=data.locale,
        )
        if user.role is UserRole.PRO and account.photo_key is not None and "photo_key" in sent:
            await ProService(self._session).adopt_photo_if_missing(user.id, account.photo_key)
        # Signed before the commit: a storage failure leaves the update uncommitted (#290).
        photo = self.prepare_photo(account)
        terms_required = await self.terms_required(account)
        await self._session.commit()
        logger.info("user_updated", extra={"user_id": str(user.id), "fields": sorted(sent)})
        return self.present(account, photo, terms_required)

    async def login(self, data: LoginRequest) -> AuthResponse:
        credentials = await self._users.get_credentials_by_email(data.email)
        # A guest (#86, a web request's customer) never signs in: refused like a wrong password.
        guest = credentials is not None and credentials.account.status is UserStatus.GUEST
        # One Argon2 verify on every path, so the timing does not tell whether the email exists.
        # No lock before it: a wrong password never waits on, or holds, the user row, so
        # concurrency cannot tell a known email from an unknown one either.
        stored_hash = (
            credentials.password_hash
            if credentials is not None and not guest
            else security.DUMMY_PASSWORD_HASH
        )
        matches = await asyncio.to_thread(security.verify_password, stored_hash, data.password)
        # A temporary password past its time (#856) is a wrong password. Decided here, after
        # the one verify every path makes and before any lock: the refusal is the wrong
        # password's own, in what it says and in what it costs, so it confirms nothing.
        expired = credentials is not None and (
            password_state(credentials.account, datetime.now(UTC))
            is PasswordState.TEMPORARY_EXPIRED
        )
        if credentials is None or guest or not matches or expired:
            reason = (
                "unknown_email"
                if credentials is None
                else "guest"
                if guest
                else "bad_password"
                if not matches
                else "temporary_password_expired"
            )
            logger.info("auth_login_failed", extra={"reason": reason})
            raise InvalidCredentialsError
        # The password matched: lock the user row until the session is committed, and check
        # that nothing changed since the verify. A password reset that committed meanwhile
        # changed the hash, so this login fails; one that starts now waits for this session,
        # then revokes it. A rehash below can never overwrite a newer password.
        locked = await self._users.get_credentials_by_email(data.email, lock=True)
        if locked is None or locked.password_hash != stored_hash:
            logger.info("auth_login_failed", extra={"reason": "changed_during_login"})
            raise InvalidCredentialsError
        user = locked.account
        if user.status is UserStatus.DELETED:
            # Unreachable by email (it was replaced, #97); refused like any wrong login anyway.
            logger.info("auth_login_failed", extra={"reason": "deleted"})
            raise InvalidCredentialsError
        if user.status is UserStatus.SUSPENDED:
            raise AccountSuspendedError
        if security.password_needs_rehash(stored_hash):
            new_hash = await asyncio.to_thread(security.hash_password, data.password)
            # The same password: a temporary one stays temporary, with its expiry.
            await self._users.rehash_password(user.id, new_hash)
        return await self._start_session(user)

    async def change_password(self, user: UserAccount, data: PasswordChangeRequest) -> AuthResponse:
        """Replaces the caller's password with one they chose, ends every session of theirs
        and starts a new one (#856). The one way out of a temporary password.

        - The new password passes the registration's length rule first; outside it the 422
          names the limit (PasswordLengthError).
        - The current one is checked as a login checks it: one Argon2 verify, before any
          lock, and a wrong one and an expired temporary one both answer the login's own 401
          invalid_credentials.
        - The same password again is refused (SamePasswordError): nothing would change.
        - Then the row is locked (FOR NO KEY UPDATE, the order of every writer of sessions:
          the user, then the token families) and read again: a reset or another change that
          committed since the check changed the hash, so this one is refused as a wrong
          password. The hash is written with the temporary state cleared in one UPDATE,
          every refresh token is revoked, and the new session is committed with them.
        Logs and the audit row carry the user id, the role and the kind of password: never a
        password or a hash.
        """
        check_new_password_length(data.new_password, self._config.password_min_length)
        credentials = await self._users.credentials(user.id)
        if credentials is None:
            self._refuse_change(user, "unknown_user")
        stored_hash = credentials.password_hash
        matches = await asyncio.to_thread(
            security.verify_password, stored_hash, data.current_password
        )
        state = password_state(credentials.account, datetime.now(UTC))
        if not matches or state is PasswordState.TEMPORARY_EXPIRED:
            self._refuse_change(user, "temporary_password_expired" if matches else "bad_password")
        if data.new_password == data.current_password:
            logger.info(
                "auth_password_change_refused",
                extra={"user_id": str(user.id), "reason": "same_password"},
            )
            raise SamePasswordError
        # Hashed before the lock: Argon2 never runs while the row is held.
        new_hash = await asyncio.to_thread(security.hash_password, data.new_password)
        locked = await self._users.get_for_status_change(user.id)
        if (
            locked is None
            or locked.account.status is not UserStatus.ACTIVE
            or locked.password_hash != stored_hash
        ):
            self._refuse_change(user, "changed_during_change")
        account = await self._users.set_own_password(user.id, new_hash)
        await self._refresh_tokens.revoke_all_for_user(user.id, datetime.now(UTC))
        await AuditService(self._session).record_party_action(
            user.id,
            AuditAction.PASSWORD_CHANGE,
            AuditEntity(AuditEntityType.USER, user.id),
            {"role": locked.account.role.value, "password_state": state.value},
            {"password_state": PasswordState.OWN.value},
        )
        response = await self._start_session(account)
        logger.info("auth_password_changed", extra={"user_id": str(user.id)})
        return response

    @staticmethod
    def _refuse_change(user: UserAccount, reason: str) -> NoReturn:
        logger.info(
            "auth_password_change_refused", extra={"user_id": str(user.id), "reason": reason}
        )
        raise InvalidCredentialsError

    async def refresh(self, refresh_token: str) -> AuthResponse:
        """Rotates the refresh token: the old one is spent, its successor joins the family.

        The successor is derived from the old token (successor_refresh_token), so presenting the
        old token again within REFRESH_REUSE_GRACE_SECONDS, while the successor is still unused,
        returns that same successor: the app retried after losing the response (#152). Any other
        reuse of a rotated token is theft, and the family is revoked.
        """
        now = datetime.now(UTC)
        token = await self._refresh_tokens.get_by_hash_for_update(
            security.hash_refresh_token(refresh_token)
        )
        if token is None:
            raise InvalidRefreshTokenError
        if token.revoked_at is not None:
            if token.replaced_by_id is not None:
                replay = await self._grace_replay(token, refresh_token, now)
                if replay is not None:
                    return replay
                # Already rotated, so a copy leaked: the owner or a thief holds the newest token.
                logger.warning(
                    "auth_refresh_reuse_detected",
                    extra={"user_id": str(token.user_id), "family_id": str(token.family_id)},
                )
                await self._revoke_family(token.family_id, now)
            raise InvalidRefreshTokenError
        if token.expires_at <= now:
            raise InvalidRefreshTokenError
        user = await self._users.get_by_id(token.user_id)
        if user is None or user.status is not UserStatus.ACTIVE:
            await self._revoke_family(token.family_id, now)
            raise InvalidRefreshTokenError
        new_refresh_token = security.successor_refresh_token(
            refresh_token, self._config.refresh_rotation_key
        )
        replacement = await self._add_refresh_token(user, token.family_id, new_refresh_token, now)
        token.revoked_at = now
        token.replaced_by_id = replacement.id
        return await self._issue_tokens(user, token.family_id, new_refresh_token, now)

    async def _grace_replay(
        self, token: RefreshToken, presented: str, now: datetime
    ) -> AuthResponse | None:
        """The same successor again, if `token` was rotated within the grace window and that
        successor is still unused and unexpired; None otherwise (the caller treats it as reuse).

        The family lock taken by get_by_hash_for_update serializes concurrent retries. No row is
        created and no expiry changes: the client simply gets back what it lost.
        """
        grace = self._config.refresh_reuse_grace_seconds
        if token.revoked_at is None or token.replaced_by_id is None or grace <= 0:
            return None
        if now - token.revoked_at > timedelta(seconds=grace):
            return None
        successor = await self._refresh_tokens.get_by_id(token.replaced_by_id)
        if successor is None or successor.revoked_at is not None or successor.expires_at <= now:
            return None
        raw = security.successor_refresh_token(presented, self._config.refresh_rotation_key)
        if not hmac.compare_digest(security.hash_refresh_token(raw), successor.token_hash):
            return None  # a successor issued before #152 was random: it cannot be re-derived
        user = await self._users.get_by_id(token.user_id)
        if user is None or user.status is not UserStatus.ACTIVE:
            return None
        logger.info(
            "auth_refresh_grace_replay",
            extra={"user_id": str(token.user_id), "family_id": str(token.family_id)},
        )
        return await self._issue_tokens(user, token.family_id, raw, now)

    async def logout(self, refresh_token: str) -> None:
        """Revokes the session of a known token. An unknown token is ignored, without a sign."""
        token = await self._refresh_tokens.get_by_hash_for_update(
            security.hash_refresh_token(refresh_token)
        )
        if token is not None:
            await self._revoke_family(token.family_id, datetime.now(UTC))

    async def _start_session(self, user: UserAccount) -> AuthResponse:
        """Issues an access token and the first refresh token of a new family, then commits."""
        now = datetime.now(UTC)
        refresh_token = security.new_refresh_token()
        family_id = uuid.uuid4()
        await self._add_refresh_token(user, family_id, refresh_token, now)
        return await self._issue_tokens(user, family_id, refresh_token, now)

    async def _add_refresh_token(
        self, user: UserAccount, family_id: uuid.UUID, refresh_token: str, now: datetime
    ) -> RefreshToken:
        return await self._refresh_tokens.add(
            RefreshToken(
                user_id=user.id,
                family_id=family_id,
                token_hash=security.hash_refresh_token(refresh_token),
                expires_at=now + timedelta(seconds=self._config.refresh_token_ttl_seconds),
            )
        )

    async def _issue_tokens(
        self, user: UserAccount, family_id: uuid.UUID, refresh_token: str, now: datetime
    ) -> AuthResponse:
        """Prepares the photo, creates the family's access token, commits the refresh token rows
        and builds the response. The photo comes first: it is the step that can fail, and a
        failure must leave the rotation uncommitted, with the presented token unspent (#290).
        """
        photo = self.prepare_photo(user)
        terms_required = await self.terms_required(user)
        access_token = security.create_access_token(
            user_id=user.id,
            role=user.role,
            session_id=family_id,
            secret=self._config.jwt_secret,
            ttl_seconds=self._config.access_token_ttl_seconds,
            now=now,
        )
        await self._session.commit()
        return AuthResponse(
            user=self.present(user, photo, terms_required),
            access_token=access_token,
            refresh_token=refresh_token,
            expires_in=self._config.access_token_ttl_seconds,
        )

    async def _revoke_family(self, family_id: uuid.UUID, now: datetime) -> None:
        """Commits at once: on a failed refresh the revocation must outlive the error."""
        await self._refresh_tokens.revoke_family(family_id, now)
        await self._session.commit()


async def revoke_all_sessions(session: AsyncSession, user_id: uuid.UUID) -> None:
    """Revokes every session of the user in the caller's transaction, which commits (an
    account deletion, #97, and the worker's second pass): their refresh tokens are refused, and
    their access tokens at the next request (#161)."""
    await RefreshTokenRepository(session).revoke_all_for_user(user_id, datetime.now(UTC))


async def authenticate_access_token(
    token: str, *, session: AsyncSession, users: UserService, config: AuthConfig
) -> UserAccount:
    """The active user the access token belongs to, while its session is open. Raises
    InvalidTokenError otherwise.

    Both are read on every request, never cached, so nothing waits for the token to expire:
    - the account: suspended or gone is refused, and the role is the account's current one
      (a demoted admin's token still carries the old role, which nothing reads);
    - the session, `sid` (#161): a revoked family is refused. A token without `sid` was issued
      before #161 and names no session: it works until it expires, at most
      ACCESS_TOKEN_TTL_SECONDS after the deploy, so the deploy logs nobody out.
    Both are database reads, no Redis: with the database down the request fails, it never
    passes (closed for every route).
    """
    try:
        claims = security.decode_access_token(token, secret=config.jwt_secret)
    except security.InvalidAccessTokenError:
        raise InvalidTokenError from None
    user = await users.get_by_id(claims.user_id)
    if user is None or user.status is not UserStatus.ACTIVE:
        raise InvalidTokenError
    if claims.session_id is not None:
        sessions = RefreshTokenRepository(session)
        if not await sessions.family_is_live(claims.session_id, claims.user_id):
            raise InvalidTokenError
    return user
