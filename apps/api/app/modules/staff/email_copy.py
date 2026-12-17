"""Copy of the staff invite email (#721), in English and Spanish, in the branded layout
(app.email_layout, #92).

The one email with a link: to the panel's invite page, with the one-time token in the
fragment. No inviter and no name: whoever reads it may not have expected it.
"""

from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

from app.email_layout import BRAND, EmailContent, Link, SenderIdentity, render_email

DEFAULT_LOCALE: Final = "en"


@dataclass(frozen=True)
class _InviteCopy:
    subject: str
    invited_line: str
    link_text: str
    expiry_line: str  # {hours}
    ignore_line: str
    reason: str


STAFF_INVITE: Final = MappingProxyType(
    {
        "en": _InviteCopy(
            subject=f"You are invited to the {BRAND} team panel",
            invited_line=f"You have been invited to the {BRAND} team panel.",
            link_text="Choose your password",
            expiry_line="The link works once and expires in {hours} hours.",
            ignore_line="If you did not expect this invitation, you can ignore this email.",
            reason=(
                f"You are getting this email because a {BRAND} administrator invited this "
                "address to the team panel."
            ),
        ),
        "es": _InviteCopy(
            subject=f"Te invitaron al panel del equipo de {BRAND}",
            invited_line=f"Te invitaron al panel del equipo de {BRAND}.",
            link_text="Elige tu contraseña",
            expiry_line="El enlace se puede usar una sola vez y vence en {hours} horas.",
            ignore_line="Si no esperabas esta invitación, puedes ignorar este correo.",
            reason=(
                f"Recibes este correo porque un administrador de {BRAND} invitó esta dirección "
                "al panel del equipo."
            ),
        ),
    }
)


def staff_invite_email(
    locale: str, url: str, ttl_seconds: int, *, sender: SenderIdentity
) -> EmailContent:
    """The invite email in the agent's locale (English when it has no copy); `url` is the
    panel's invite page with the token in its fragment."""
    language = locale if locale in STAFF_INVITE else DEFAULT_LOCALE
    copy = STAFF_INVITE[language]
    # Rounded down, so the email never promises more time than the link has.
    hours = max(1, ttl_seconds // 3600)
    return render_email(
        locale=language,
        subject=copy.subject,
        paragraphs=[
            (copy.invited_line,),
            ((Link(copy.link_text, url),),),
            (copy.expiry_line.format(hours=hours),),
            (copy.ignore_line,),
        ],
        reason=copy.reason,
        sender=sender,
    )
