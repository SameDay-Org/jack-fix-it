"""The support emails, in English and Spanish, in the branded layout (app.email_layout, #92).

The public form's confirmation (#643, "support-ticket-received"): fixed words only, no name,
message or anything else the visitor typed. Anyone can type any address into the form, so the
email it sends must carry nothing a stranger chose. Plain and neutral: no links, no promises.

A staff reply (#775, "support-ticket-reply"): the staff member's own text, as plain text (the
layout escapes it; nothing from staff is ever HTML), and fixed words around it. The subject and
the topic line are the topic's label in the person's language: nothing the writer or the staff
member typed reaches a header.
"""

import re
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

from app.email_layout import (
    DEFAULT_LOCALE,
    EmailContent,
    Paragraph,
    SenderIdentity,
    render_email,
)
from app.modules.support.models import TicketTopic

# The name the brief gives this email; the Resend idempotency key starts with it.
TICKET_RECEIVED: Final = "support-ticket-received"
# The name of a staff reply; the Resend idempotency key starts with it.
TICKET_REPLY: Final = "support-ticket-reply"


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


@dataclass(frozen=True)
class _ReplyCopy:
    subject: str  # "Re: {topic}"
    topics: MappingProxyType[TicketTopic, str]
    about: str  # "About: {topic}"
    answer: str
    reason: str


TICKET_REPLY_COPY: Final = MappingProxyType(
    {
        "en": _ReplyCopy(
            subject="Re: {topic}",
            topics=MappingProxyType(
                {
                    TicketTopic.ACCOUNT: "Your account",
                    TicketTopic.PAYMENT: "A payment",
                    TicketTopic.JOB: "A job",
                    TicketTopic.SAFETY: "Safety",
                    TicketTopic.APP_PROBLEM: "A problem with the app",
                    TicketTopic.OTHER: "Your message",
                }
            ),
            about="About: {topic}",
            answer="You can answer this email: your answer reaches our team.",
            reason="You are getting this email because you wrote to John Got It support.",
        ),
        "es": _ReplyCopy(
            subject="Re: {topic}",
            topics=MappingProxyType(
                {
                    TicketTopic.ACCOUNT: "Tu cuenta",
                    TicketTopic.PAYMENT: "Un pago",
                    TicketTopic.JOB: "Un trabajo",
                    TicketTopic.SAFETY: "Seguridad",
                    TicketTopic.APP_PROBLEM: "Un problema con la app",
                    TicketTopic.OTHER: "Tu mensaje",
                }
            ),
            about="Sobre: {topic}",
            answer="Puedes responder a este correo: tu respuesta llega a nuestro equipo.",
            reason="Recibes este correo porque escribiste al soporte de John Got It.",
        ),
    }
)


def reply_paragraphs(body: str) -> list[Paragraph]:
    """The staff member's text as the layout's paragraphs: a blank line starts one, a line
    break stays a line break. Plain text: the layout escapes every character of it."""
    text = body.replace("\r\n", "\n").replace("\r", "\n").strip()
    return [
        tuple(line.rstrip() for line in block.split("\n"))
        for block in re.split(r"\n[ \t]*\n", text)
        if block.strip()
    ]


def ticket_reply_email(
    locale: str, topic: TicketTopic, body: str, *, sender: SenderIdentity, about_account: bool
) -> EmailContent:
    """A staff reply in the person's language (English when it has no copy). The subject and
    the topic line are fixed words by the topic; `body` is the staff text."""
    language = locale if locale in TICKET_REPLY_COPY else DEFAULT_LOCALE
    copy = TICKET_REPLY_COPY[language]
    label = copy.topics[topic]
    return render_email(
        locale=language,
        subject=copy.subject.format(topic=label),
        paragraphs=[
            *reply_paragraphs(body),
            (copy.about.format(topic=label),),
            (copy.answer,),
        ],
        reason=copy.reason,
        sender=sender,
        about_account=about_account,
    )
