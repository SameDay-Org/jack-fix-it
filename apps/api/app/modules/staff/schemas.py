import uuid
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.config import PASSWORD_MAX_LENGTH
from app.modules.addresses.schemas import NO_NUL
from app.modules.auth.schemas import NormalizedEmail
from app.modules.staff.types import Permission
from app.modules.users.names import PersonName
from app.modules.users.types import Locale, UserRole, UserStatus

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
    invite: InviteOut
    invite_email_sent: bool = Field(
        description="False when the email provider failed: the account and invite stand, and "
        "POST /v1/admin/agents/{id}/invite sends it again."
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
        description="The latest invite, or null for an account that never had one."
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
    """The body of a deactivation or a reactivation (#722); the whole body is optional."""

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


class PermissionSetIn(BaseModel):
    """Turn one permission on or off (#723)."""

    model_config = ConfigDict(extra="forbid")

    granted: bool


class StaffMeOut(BaseModel):
    """Who is asking and what they may do, for the panel's menus (#723)."""

    id: uuid.UUID
    role: Literal[UserRole.AGENT, UserRole.ADMIN]
    permissions: list[Permission] = Field(
        description="Sorted by name; every permission for an admin. Read from the database on "
        "every call."
    )
