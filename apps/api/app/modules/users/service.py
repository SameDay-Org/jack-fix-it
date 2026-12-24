"""Users: the only way other modules read or create accounts. The caller owns the commit.

Returns UserAccount / UserCredentials values (types.py), never the ORM model (ADR 0003).
"""

import logging
import uuid
from collections.abc import Collection
from datetime import datetime

from sqlalchemy import Select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import violated_constraint
from app.modules.uploads.keys import owned_upload
from app.modules.uploads.schemas import UploadPurpose
from app.modules.users import public_codes
from app.modules.users.errors import (
    EmailAlreadyRegisteredError,
    HomeLocationIncompleteError,
    InvalidPhotoError,
    NamesIncompleteError,
    PhoneUnavailableError,
    PublicCodeExhaustedError,
)
from app.modules.users.models import User
from app.modules.users.names import safe_first_name, safe_public_name
from app.modules.users.repository import UserRepository
from app.modules.users.types import (
    GUEST_EMAIL_DOMAIN,
    GUEST_PASSWORD_HASH,
    KEEP,
    ContactPoints,
    Keep,
    Locale,
    NamedAccount,
    PartyNames,
    UserAccount,
    UserCredentials,
    UserRole,
    UserStatus,
)
from app.redaction import KnownValues

logger = logging.getLogger(__name__)

# Named by app.db.NAMING_CONVENTION.
_EMAIL_UNIQUE_CONSTRAINT = "uq_users_email"
_PHONE_UNIQUE_CONSTRAINT = "uq_users_phone"
_PUBLIC_CODE_UNIQUE_CONSTRAINT = "uq_users_public_code"


class UserService:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._users = UserRepository(session)

    @staticmethod
    def guest_ids() -> Select[uuid.UUID]:
        """The ids of the guests, the customers of web requests (#86), as a statement: the
        dispatch sweep leaves their requests out."""
        return UserRepository.guest_ids()

    async def is_guest(self, user_id: uuid.UUID) -> bool:
        """Whether the user is a guest (#86): a web request's customer, never dispatched."""
        return await self._users.is_guest(user_id)

    async def create_guest(self, locale: Locale) -> UserAccount:
        """Inserts a guest customer for one web request (#86), in the caller's transaction:
        no name, no phone, an email no one receives, a hash no password verifies (types). It
        can never sign in; the request's web contact holds who to call."""
        for attempt in range(1, public_codes.MAX_TRIES + 1):
            user = User(
                email=f"guest-{uuid.uuid4().hex}@{GUEST_EMAIL_DOMAIN}",
                password_hash=GUEST_PASSWORD_HASH,
                role=UserRole.CUSTOMER,
                locale=locale,
                status=UserStatus.GUEST,
                public_code=public_codes.generate_public_code(),
            )
            savepoint = await self._session.begin_nested()
            try:
                await self._users.add(user)
            except IntegrityError as exc:
                await savepoint.rollback()
                if violated_constraint(exc) == _PUBLIC_CODE_UNIQUE_CONSTRAINT:
                    logger.warning("public_code_collision", extra={"attempt": attempt})
                    continue
                raise
            await savepoint.commit()
            return _to_account(user)
        raise PublicCodeExhaustedError

    @staticmethod
    def deleted_ids() -> Select[uuid.UUID]:
        """The ids of the deleted accounts (#97), as a statement for another module's query."""
        return UserRepository.deleted_ids()

    @staticmethod
    def active_ids_of_role(role: UserRole) -> Select[uuid.UUID]:
        """The ids of the active (not suspended) accounts with `role`, as a statement for
        another module's query: one statement then decides who may be shown (#78)."""
        return UserRepository.active_ids_of_role(role)

    @staticmethod
    def photo_keys_among(keys: Collection[str]) -> Select[str | None]:
        """The upload keys among `keys` that a user holds as their ID photo (#250), as a
        statement (the uploads sweep of unreferenced uploads, #191)."""
        return UserRepository.photo_keys_among(keys)

    async def active_ids_with_role(
        self, user_ids: Collection[uuid.UUID], role: UserRole, *, lock: bool = False
    ) -> set[uuid.UUID]:
        """The ids among `user_ids` of active (not suspended) accounts with `role`. `lock`:
        those accounts' rows FOR SHARE until the caller's transaction ends (#511), so a role or
        status change committed first is read, and one made after waits for that commit."""
        return await self._users.active_ids_with_role(user_ids, role, lock=lock)

    async def ids_with_role(
        self, user_ids: Collection[uuid.UUID], role: UserRole
    ) -> set[uuid.UUID]:
        """The ids among `user_ids` of accounts with `role`, whatever their status."""
        return await self._users.ids_with_role(user_ids, role)

    async def contact_points(
        self, user_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, ContactPoints]:
        """Each user's email and phone, read in one query. Only for masking a party's own
        details in text shown to the other side: a customer's to pros (#172), a pro's to the
        customer (#188). Never logged or returned to anyone."""
        return {
            user_id: ContactPoints(email=email, phone=phone)
            for user_id, email, phone in await self._users.contact_points(user_ids)
        }

    async def public_names(self, user_ids: Collection[uuid.UUID]) -> PartyNames:
        """Each user's public name ("María P.", names.safe_public_name), read in one query;
        None when a name is missing or shows a contact detail, the user's own email and phone
        included, and for a deleted account (#97), whose id is in `deleted` (PartyNames). The
        contacts never leave this module, and the full name only through `legal_name` (staff's
        review of a pro)."""
        rows = await self._users.names(user_ids)
        return PartyNames(
            names={
                user_id: None
                if status is UserStatus.DELETED
                else safe_public_name(
                    first, last, KnownValues(emails=(email,), phones=(phone,) if phone else ())
                )
                for user_id, first, last, email, phone, status in rows
            },
            deleted=frozenset(
                user_id for user_id, *_, status in rows if status is UserStatus.DELETED
            ),
        )

    async def legal_name(self, user_id: uuid.UUID) -> str | None:
        """The account's first and last name as stored, for the staff member who matches a
        pro's ID document to the account (#41): the audited staff detail of one pro only,
        never a list and never another user's view. None when the account has neither name,
        and for a deleted account (#97: the view's pro_deleted says so)."""
        rows = await self._users.names({user_id})
        if any(status is UserStatus.DELETED for *_, status in rows):
            return None
        parts = [name for _, first, last, _, _, _ in rows for name in (first, last) if name]
        return " ".join(parts) or None

    async def active_staff(self) -> list[tuple[uuid.UUID, str | None, UserRole]]:
        """Every active agent and admin: id, first name alone (None when missing or showing a
        contact, as first_names) and role, by first name (#82: the panel's assignee pickers)."""
        return [
            (
                user_id,
                safe_first_name(
                    first, KnownValues(emails=(email,), phones=(phone,) if phone else ())
                ),
                role,
            )
            for user_id, first, role, email, phone in await self._users.active_staff()
        ]

    async def first_names(self, user_ids: Collection[uuid.UUID]) -> PartyNames:
        """Each user's first name alone, read in one query: what the pro of a paid job sees of
        the customer (#63). None when it is missing or shows a contact detail, the user's own
        email and phone included (names.safe_first_name), and for a deleted account (#97),
        whose id is in `deleted`. Never the last name or a contact."""
        rows = await self._users.names(user_ids)
        return PartyNames(
            names={
                user_id: None
                if status is UserStatus.DELETED
                else safe_first_name(
                    first, KnownValues(emails=(email,), phones=(phone,) if phone else ())
                )
                for user_id, first, _, email, phone, status in rows
            },
            deleted=frozenset(
                user_id for user_id, *_, status in rows if status is UserStatus.DELETED
            ),
        )

    async def named_accounts(
        self, user_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, NamedAccount]:
        """Each account among `user_ids`, for the admins' reads of the audit log (#727), in one
        query: its public name ("María P."), else its first name alone (a staff account may have
        no last name), None when neither can be shown (as public_names and first_names withhold
        them) or the account was deleted (#97); its role; whether it was deleted. Never a
        contact or a last name."""
        accounts = {}
        for user in await self._users.get_many(user_ids):
            known = KnownValues(emails=(user.email,), phones=(user.phone,) if user.phone else ())
            deleted = user.status is UserStatus.DELETED
            accounts[user.id] = NamedAccount(
                name=None
                if deleted
                else safe_public_name(user.first_name, user.last_name, known)
                or safe_first_name(user.first_name, known),
                role=user.role,
                deleted=deleted,
            )
        return accounts

    @staticmethod
    def customer_photos(
        user_ids: Collection[uuid.UUID] | None = None,
    ) -> Select[uuid.UUID, str | None]:
        """(owner_id, file_key) of the customers with an ID photo (#250) among `user_ids` (None:
        all), never a deleted account's (#97), as a statement: what their pros may be shown, as
        its safe copy (profile_photos). The caller decides who may see it."""
        return UserRepository.customer_photos(user_ids)

    async def get_by_id(self, user_id: uuid.UUID) -> UserAccount | None:
        user = await self._users.get_by_id(user_id)
        return _to_account(user) if user else None

    async def staff_accounts(self, limit: int = 500) -> list[UserAccount]:
        """Every agent and admin, any status, oldest first: the admin's team list (#721)."""
        return [_to_account(user) for user in await self._users.staff_accounts(limit)]

    async def get_current_shared(self, user_id: uuid.UUID) -> UserAccount | None:
        """The account as last committed, read now (get_by_id answers a copy the session still
        holds, if any), share-locked until the transaction ends: a role or status change cannot
        commit before the caller does."""
        user = await self._users.get_by_id_for_share(user_id)
        return _to_account(user) if user else None

    async def get_current_key_shared(self, user_id: uuid.UUID) -> UserAccount | None:
        """The account as last committed, read now, its row locked FOR KEY SHARE until the
        transaction ends: an account deletion (get_for_update) cannot start before the caller
        commits, and one that started first is waited for and seen. Taken before any other
        row the caller locks, it keeps the deletion's order (the user, then their rows), so
        the two never deadlock. Nothing else waits for it."""
        user = await self._users.get_by_id_for_key_share(user_id)
        return _to_account(user) if user else None

    async def credentials(self, user_id: uuid.UUID) -> UserCredentials | None:
        """The account and its password hash, unlocked: an account deletion's password check
        (#97), made before it takes any lock."""
        user = await self._users.get_by_id(user_id)
        if user is None:
            return None
        return UserCredentials(account=_to_account(user), password_hash=user.password_hash)

    async def get_for_update(self, user_id: uuid.UUID) -> UserCredentials | None:
        """The account and its password hash as last committed, its row locked FOR UPDATE
        until the transaction ends (an account deletion, #97): a second deletion, a login, a
        password reset, a profile or phone write of the user waits for it, and so does the
        insert of any row that references the user."""
        user = await self._users.get_by_id_for_deletion(user_id)
        if user is None:
            return None
        return UserCredentials(account=_to_account(user), password_hash=user.password_hash)

    async def get_for_status_change(self, user_id: uuid.UUID) -> UserCredentials | None:
        """The account and its password hash as last committed, its row locked FOR NO KEY
        UPDATE until the transaction ends (a staff account's deactivation or reactivation,
        #722): a second status change, a login, a password reset, an invite's re-send or accept
        and the share-locked staff checks wait for it. The insert of a row that references the
        user does not, unlike under get_for_update: a token refresh inserts its successor while
        it holds its family's lock, which a deactivation takes after this row, so under FOR
        UPDATE the two wait on each other and Postgres ends one of them (PR #784)."""
        user = await self._users.get_by_id_for_update(user_id)
        if user is None:
            return None
        return UserCredentials(account=_to_account(user), password_hash=user.password_hash)

    async def anonymise(self, user_id: uuid.UUID) -> None:
        """Anonymises the account in place (#97); the caller holds its row (get_for_update) and
        owns the commit. The row stays: jobs, payments, reviews and the audit log point at it.

        - The email becomes a unique address under the reserved .invalid domain: never
          deliverable, never typed at a login (NormalizedEmail refuses it), and the real one is
          free for a new account.
        - The password hash becomes a value no password matches (verify_password is False).
        - The phone, names, home city and state and ID photo go; a new public code is drawn,
          so the old card's code names nobody.
        - Status deleted, with its time: no login, refresh, access token or reset passes.
        The Stripe Customer id stays: the payments' reconciliation reads it, and the Customer
        holds no name or email (payments.service)."""
        email = f"deleted-{uuid.uuid4().hex}@deleted.invalid"
        password_hash = f"!deleted-{uuid.uuid4().hex}"
        for attempt in range(1, public_codes.MAX_TRIES + 1):
            savepoint = await self._session.begin_nested()
            try:
                await self._users.anonymise(
                    user_id,
                    email=email,
                    password_hash=password_hash,
                    public_code=public_codes.generate_public_code(),
                )
            except IntegrityError as exc:
                await savepoint.rollback()
                if violated_constraint(exc) == _PUBLIC_CODE_UNIQUE_CONSTRAINT:
                    logger.warning("public_code_collision", extra={"attempt": attempt})
                    continue
                raise
            await savepoint.commit()
            return
        raise PublicCodeExhaustedError

    async def get_by_email(self, email: str) -> UserAccount | None:
        """Exact match: emails are stored lowercase, so pass a normalized email."""
        user = await self._users.get_by_email(email)
        return _to_account(user) if user else None

    async def get_credentials_by_email(
        self, email: str, *, lock: bool = False
    ) -> UserCredentials | None:
        """For login and password reset. Exact match: emails are stored lowercase, so pass a
        normalized email. `lock` holds the user row until the transaction ends and reads it as
        last committed, so a login (after its password matched) and a password reset of the
        same user run one after the other."""
        user = await self._users.get_by_email(email, lock=lock)
        if user is None:
            return None
        return UserCredentials(account=_to_account(user), password_hash=user.password_hash)

    async def create_user(
        self,
        *,
        email: str,
        password_hash: str,
        role: UserRole,
        locale: str,
        first_name: str | None = None,
        last_name: str | None = None,
        temporary_password_until: datetime | None = None,
    ) -> UserAccount:
        """Inserts an active user. A taken email, even from a concurrent request, is a 409.

        `temporary_password_until`: the hash is of a temporary password an admin typed (#856),
        which works until then and must be changed at the first login; None for a password
        the holder chose.

        The names are validated PersonName values, both or neither (callers check). The public
        code (#250) is drawn here, for every path that creates a user: a code another account
        holds (even one inserted concurrently) is drawn again, up to public_codes.MAX_TRIES;
        then PublicCodeExhaustedError, a generic 500 that names no code."""
        for attempt in range(1, public_codes.MAX_TRIES + 1):
            user = User(
                email=email,
                password_hash=password_hash,
                role=role,
                locale=locale,
                status=UserStatus.ACTIVE,
                first_name=first_name,
                last_name=last_name,
                public_code=public_codes.generate_public_code(),
                must_change_password=temporary_password_until is not None,
                temp_password_expires_at=temporary_password_until,
            )
            savepoint = await self._session.begin_nested()
            try:
                await self._users.add(user)
            except IntegrityError as exc:
                await savepoint.rollback()
                constraint = violated_constraint(exc)
                if constraint == _EMAIL_UNIQUE_CONSTRAINT:
                    raise EmailAlreadyRegisteredError from None
                if constraint == _PUBLIC_CODE_UNIQUE_CONSTRAINT:
                    logger.warning("public_code_collision", extra={"attempt": attempt})
                    continue
                raise
            await savepoint.commit()
            return _to_account(user)
        raise PublicCodeExhaustedError

    async def set_role(self, user_id: uuid.UUID, role: UserRole, *, expected: UserRole) -> bool:
        """For the staff CLI only (scripts/create_staff_user.py); the caller owns the commit.

        Compare-and-set in one UPDATE: the role changes only if it is still `expected`, the
        role the caller validated. False when another change landed first; nothing is written.
        """
        return await self._users.update_role(user_id, role, expected=expected)

    async def update_profile(
        self,
        user_id: uuid.UUID,
        *,
        first_name: str | None = None,
        last_name: str | None = None,
        home_city: str | Keep | None = KEEP,
        home_state: str | Keep | None = KEEP,
        photo_key: str | Keep | None = KEEP,
        locale: Locale | None = None,
    ) -> UserAccount:
        """Sets the caller's own names, home city and state, ID photo and app language (#165,
        #250, #218); the caller owns the commit. A name or the locale given as None keeps the
        stored one; a card field given as KEEP does, and None clears it.

        Every check runs before the row changes, so a refusal stores nothing:
        - `photo_key` must be a well-formed profile_photo upload key of this very user
          (uploads.service.owned_upload): anyone else's, another purpose or a malformed one
          is InvalidPhotoError (422), without saying which check failed.
        - The city and the state are set together or cleared together
          (HomeLocationIncompleteError, 422); the database CHECK backs it.
        - The row is locked, so the names check sees what is committed: a name may change
          alone only when the other is already stored (NamesIncompleteError, 422). A PATCH
          without names leaves them alone, stored or not.
        """
        if (
            not isinstance(photo_key, Keep)
            and photo_key is not None
            and owned_upload(photo_key, user_id, UploadPurpose.PROFILE_PHOTO) is None
        ):
            raise InvalidPhotoError
        if isinstance(home_city, Keep) != isinstance(home_state, Keep) or (home_city is None) != (
            home_state is None
        ):
            raise HomeLocationIncompleteError
        user = await self._users.get_by_id_for_update(user_id)
        if user is None:
            raise LookupError("user not found")
        if first_name is not None or last_name is not None:
            first = first_name if first_name is not None else user.first_name
            last = last_name if last_name is not None else user.last_name
            if first is None or last is None:
                raise NamesIncompleteError
            user.first_name, user.last_name = first, last
        if not isinstance(home_city, Keep) and not isinstance(home_state, Keep):
            user.home_city, user.home_state = home_city, home_state
        if not isinstance(photo_key, Keep):
            user.photo_key = photo_key
        if locale is not None:
            user.locale = locale
        await self._session.flush()
        return _to_account(user)

    async def rehash_password(self, user_id: uuid.UUID, password_hash: str) -> None:
        """Stores the SAME password under the hasher's current parameters (a login's rehash):
        the hash alone, so a temporary password stays temporary. A new password never comes
        through here: set_own_password or set_temporary_password writes it with its kind."""
        await self._users.rehash_password(user_id, password_hash)

    async def set_own_password(self, user_id: uuid.UUID, password_hash: str) -> UserAccount:
        """Stores a password the holder chose (the change of password, the emailed reset, an
        invite's accept) and clears the temporary state with it (#856), in one UPDATE: no
        path leaves an own password marked as temporary, or expiring. The caller holds the
        row's lock and owns the commit; the account is answered as now stored."""
        return await self._set_password(user_id, password_hash, None)

    async def set_temporary_password(
        self, user_id: uuid.UUID, password_hash: str, expires_at: datetime
    ) -> UserAccount:
        """Stores a temporary password an admin typed (#856): it works until `expires_at`, and
        with it the holder may only choose their own. One UPDATE; the caller holds the row's
        lock and owns the commit; the account is answered as now stored."""
        return await self._set_password(user_id, password_hash, expires_at)

    async def _set_password(
        self, user_id: uuid.UUID, password_hash: str, temporary_until: datetime | None
    ) -> UserAccount:
        await self._users.set_password(user_id, password_hash, temporary_until=temporary_until)
        # Read back from the row (never the session's copy), which this transaction holds.
        user = await self._users.get_by_id_for_update(user_id)
        if user is None:
            raise LookupError("user not found")
        return _to_account(user)

    async def set_status(self, user_id: uuid.UUID, status: UserStatus) -> None:
        """Writes the status in the caller's transaction, which holds the row
        (get_for_status_change) and commits (a staff account's deactivation or reactivation,
        #722)."""
        await self._users.set_status(user_id, status)

    async def stripe_customer_id(self, user_id: uuid.UUID) -> str | None:
        """The user's Stripe Customer id (#58); None until a payment created one."""
        return await self._users.get_stripe_customer_id(user_id)

    async def lock_stripe_customer_id(self, user_id: uuid.UUID) -> str | None:
        """The user's Stripe Customer id, the user's row locked until the transaction ends: the
        first saved card's create (#253) holds it, so a second call waits and reads the id."""
        return await self._users.get_stripe_customer_id_for_update(user_id)

    async def set_stripe_customer_id_if_missing(self, user_id: uuid.UUID, customer_id: str) -> bool:
        """Stores the user's Stripe Customer id unless one is stored already (another
        payment's call got there first): False then, and the stored one is the user's."""
        return await self._users.set_stripe_customer_id_if_missing(user_id, customer_id)

    async def phone_verified_by_other(self, phone: str, user_id: uuid.UUID) -> bool:
        """True when another account has verified this number."""
        return await self._users.phone_verified_by_other(phone, user_id)

    async def set_verified_phone(
        self, user_id: uuid.UUID, phone: str, verified_at: datetime
    ) -> UserAccount:
        """Stores the user's verified phone. Idempotent for the number already verified.

        A number taken by another account, even by a concurrent request, is a 409.
        """
        user = await self._users.get_by_id(user_id)
        if user is None:
            raise LookupError("user not found")
        if user.phone == phone and user.phone_verified_at is not None:
            return _to_account(user)
        savepoint = await self._session.begin_nested()
        try:
            await self._users.set_verified_phone(user_id, phone, verified_at)
        except IntegrityError as exc:
            await savepoint.rollback()
            if violated_constraint(exc) == _PHONE_UNIQUE_CONSTRAINT:
                raise PhoneUnavailableError from None
            raise
        await savepoint.commit()
        await self._session.refresh(user)
        return _to_account(user)


def _to_account(user: User) -> UserAccount:
    return UserAccount(
        id=user.id,
        email=user.email,
        role=user.role,
        locale=user.locale,
        status=user.status,
        public_code=user.public_code,
        created_at=user.created_at,
        phone=user.phone,
        phone_verified_at=user.phone_verified_at,
        first_name=user.first_name,
        last_name=user.last_name,
        home_city=user.home_city,
        home_state=user.home_state,
        photo_key=user.photo_key,
        must_change_password=user.must_change_password,
        temp_password_expires_at=user.temp_password_expires_at,
    )
