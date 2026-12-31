import uuid
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints

from app.config import PASSWORD_MAX_LENGTH
from app.modules.addresses.schemas import NO_NUL
from app.modules.auth.schemas import NormalizedEmail
from app.modules.staff.types import Permission
from app.modules.users.names import PersonName
from app.modules.users.types import Locale, PasswordState, UserRole, UserStatus

# secrets.token_urlsafe(32): 32 random bytes as unpadded base64url.
INVITE_TOKEN_PATTERN: Final = r"^[A-Za-z0-9_-]{43}$"  # noqa: S105 - a pattern, not a secret
REASON_MAX_LENGTH: Final = 500


class InviteState(StrEnum):
    PENDING = "pending"
    EXPIRED = "expired"
    ACCEPTED = "accepted"
    REVOKED = "revoked"  # replaced by a re-send


class AgentIn(BaseModel):
    """The only thing this route can create is an agent: the role is not a field."""

    model_config = ConfigDict(extra="forbid")

    first_name: PersonName
    last_name: PersonName
    email: NormalizedEmail
    locale: Locale = "en"


# A temporary password as an admin types it (#856): the registration's rule. Its length is
# the service's to check (auth.errors.check_new_password_length), so that the 422 names
# the limit; the maximum is documented here, not enforced here.
TemporaryPassword = Annotated[
    str,
    Field(
        json_schema_extra={"maxLength": PASSWORD_MAX_LENGTH},
        description=(
            "Between the server's minimum (setting PASSWORD_MIN_LENGTH, 10 by default) and "
            f"{PASSWORD_MAX_LENGTH} characters, as at registration. It works for 7 days, and "
            "the agent must replace it at their first sign-in. Outside that length the 422 "
            "says the limit: `error.min_length` or `error.max_length`."
        ),
    ),
]


class TemporaryAgentIn(AgentIn):
    """An agent made with a temporary password instead of an invite (#856): no email is sent,
    the admin hands the password over. The role is not a field here either."""

    temporary_password: TemporaryPassword


class TemporaryPasswordIn(BaseModel):
    """A new temporary password for an agent (#856)."""

    model_config = ConfigDict(extra="forbid")

    temporary_password: TemporaryPassword


class InviteOut(BaseModel):
    state: InviteState
    sent_at: datetime
    expires_at: datetime
    accepted_at: datetime | None


class AgentCreatedOut(BaseModel):
    id: uuid.UUID
    first_name: str
    last_name: str
    email: str
    role: Literal[UserRole.AGENT]
    status: UserStatus
    created_at: datetime
    invite: InviteOut | None = Field(
        description="The invite that was emailed; null for an agent made with a temporary "
        "password (POST /v1/admin/agents/temporary, #856), who has none."
    )
    invite_email_sent: bool = Field(
        description="False when the email provider failed: the account and invite stand, and "
        "POST /v1/admin/agents/{id}/invite sends it again. Always false for an agent made with "
        "a temporary password: nothing is emailed."
    )


class InviteResentOut(BaseModel):
    invite: InviteOut
    invite_email_sent: bool


class TeamMemberOut(BaseModel):
    id: uuid.UUID
    first_name: str | None
    last_name: str | None
    email: str
    role: Literal[UserRole.AGENT, UserRole.ADMIN]
    status: UserStatus
    created_at: datetime
    invite: InviteOut | None = Field(
        description="The latest invite. Null for an account with none: it never had one, or an "
        "admin set a temporary password, which removes the invites that were never accepted."
    )
    password_state: PasswordState = Field(
        description="`temporary`: an admin typed the password and it still works; the agent "
        "must replace it at their next sign-in. `temporary_expired`: its 7 days passed and it "
        "no longer signs in; set a new one (PUT /v1/admin/agents/{id}/temporary-password). "
        "`own`: any other account (#856)."
    )
    permissions: list[Permission] = Field(
        description="What the account may do in the panel, sorted by name: an agent's stored "
        "permissions (#723), every permission for an admin."
    )


class TeamListOut(BaseModel):
    staff: list[TeamMemberOut]


class InviteAcceptIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(pattern=INVITE_TOKEN_PATTERN, description="From the link's fragment.")
    new_password: str = Field(
        max_length=PASSWORD_MAX_LENGTH,
        description=(
            "Between the server's minimum (setting PASSWORD_MIN_LENGTH, 10 by default) and "
            f"{PASSWORD_MAX_LENGTH} characters, as at registration."
        ),
    )


class AgentStatusChangeIn(BaseModel):
    """The body of a deactivation (#722); the whole body is optional."""

    model_config = ConfigDict(extra="forbid")

    reason: (
        Annotated[
            str,
            StringConstraints(
                strip_whitespace=True,
                min_length=1,
                max_length=REASON_MAX_LENGTH,
                pattern=NO_NUL,
            ),
        ]
        | None
    ) = Field(
        default=None,
        description=f"Why, in the staff's own words, up to {REASON_MAX_LENGTH} characters: "
        "kept in the audit log only, never shown to the agent.",
    )


class AgentReactivateIn(AgentStatusChangeIn):
    """The body of a reactivation (#885): the password the account had does not come back, so a
    new temporary one is required."""

    temporary_password: TemporaryPassword


class PermissionSetIn(BaseModel):
    """Turn one permission on or off (#723)."""

    model_config = ConfigDict(extra="forbid")

    granted: StrictBool  # true or false, and nothing that reads like one ("yes", 1) (#871)


class StaffMeOut(BaseModel):
    """Who is asking and what they may do, for the panel's menus (#723)."""

    id: uuid.UUID
    role: Literal[UserRole.AGENT, UserRole.ADMIN]
    permissions: list[Permission] = Field(
        description="Sorted by name; every permission for an admin. Read from the database on "
        "every call."
    )
