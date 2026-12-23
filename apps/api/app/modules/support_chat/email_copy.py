"""The BDC's alert of a new live chat request (#737, "support-chat-requested"), in English and
Spanish, in the branded layout (app.email_layout, #92).

Fixed words only: no subject, no name, no message, no link. The pro's subject is read in the
panel, never in a mailbox: the email only says that someone waits. It goes to the one address
in BDC_ALERT_EMAIL, in BDC_ALERT_LOCALE.
"""

from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

from app.email_layout import BRAND, DEFAULT_LOCALE, EmailContent, SenderIdentity, render_email

# The name the brief gives this email; the Resend idempotency key starts with it.
CHAT_REQUESTED: Final = "support-chat-requested"


@dataclass(frozen=True)
class _RequestedCopy:
    subject: str
    waiting: str
    accept: str
    reason: str


CHAT_REQUESTED_COPY: Final = MappingProxyType(
    {
        "en": _RequestedCopy(
            subject="A pro is waiting in the live chat",
            waiting="A pro started a live chat with the team and is waiting for an answer.",
            accept="Open the live chat inbox in the team panel to accept it.",
            reason=(
                f"You are getting this email because this address receives the {BRAND} team's "
                "live chat alerts."
            ),
        ),
        "es": _RequestedCopy(
            subject="Un profesional espera en el chat en vivo",
            waiting="Un profesional abrió un chat en vivo con el equipo y espera una respuesta.",
            accept="Abre la bandeja del chat en vivo en el panel del equipo para aceptarlo.",
            reason=(
                "Recibes este correo porque esta dirección recibe los avisos del chat en vivo "
                f"del equipo de {BRAND}."
            ),
        ),
    }
)


def chat_requested_email(locale: str, *, sender: SenderIdentity) -> EmailContent:
    """The alert in `locale` (English when it has no copy)."""
    language = locale if locale in CHAT_REQUESTED_COPY else DEFAULT_LOCALE
    copy = CHAT_REQUESTED_COPY[language]
    return render_email(
        locale=language,
        subject=copy.subject,
        paragraphs=[(copy.waiting,), (copy.accept,)],
        reason=copy.reason,
        sender=sender,
        about_account=False,  # a team mailbox, not a user's account
    )
