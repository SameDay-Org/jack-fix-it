"""The public support form's confirmation email (#643, "support-ticket-received"), in English
and Spanish by the form's language, in the branded layout (app.email_layout, #92).

Fixed words only: no name, message or anything else the visitor typed. Anyone can type any
address into the form, so the email it sends must carry nothing a stranger chose. Plain and
neutral: no links, no promises.
"""

from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

from app.email_layout import DEFAULT_LOCALE, EmailContent, SenderIdentity, render_email

# The name the brief gives this email; the Resend idempotency key starts with it.
TICKET_RECEIVED: Final = "support-ticket-received"


@dataclass(frozen=True)
class _ReceivedCopy:
    subject: str
    received: str
    replies: str
    ignore: str


TICKET_RECEIVED_COPY: Final = MappingProxyType(
    {
        "en": _ReceivedCopy(
            subject="We got your message",
            received="Thanks for writing to John Got It. Your message reached our team.",
            replies="The team reads every message and replies by email.",
            ignore="If you did not write to us, you can ignore this email.",
        ),
        "es": _ReceivedCopy(
            subject="Recibimos tu mensaje",
            received="Gracias por escribir a John Got It. Tu mensaje llegó a nuestro equipo.",
            replies="El equipo lee cada mensaje y responde por correo.",
            ignore="Si no nos escribiste, puedes ignorar este correo.",
        ),
    }
)


def ticket_received_email(locale: str, *, sender: SenderIdentity) -> EmailContent:
    """The confirmation in the form's language (English when it has no copy)."""
    language = locale if locale in TICKET_RECEIVED_COPY else DEFAULT_LOCALE
    copy = TICKET_RECEIVED_COPY[language]
    return render_email(
        locale=language,
        subject=copy.subject,
        paragraphs=[(copy.received,), (copy.replies,), (copy.ignore,)],
        reason=None,  # the ignore line says it
        sender=sender,
        about_account=False,
    )
