"""What the live support chat announces (#737), each after the change it announces commits, and
never failing the request:

- A new chat request: one email to the BDC's mailbox (BDC_ALERT_EMAIL), "support-chat-requested"
  (support_chat.email_copy): fixed words only, in BDC_ALERT_LOCALE, through the Resend wrapper
  (app.integrations.email) with the idempotency key `support-chat-requested:<chat id>`, so the
  provider sends one per chat however many times it is asked. With no address nothing is sent and
  an info log names the chat. A send that fails, or an email account the settings cannot build
  (RESEND_API_KEY or EMAIL_FROM unset: only possible outside a deployed environment, which checks
  both at startup), is logged with the chat id and the create still answers 201.
- A new message of the team, the accept's first one included: one push to the chat's pro, kind
  `support_chat_message` (fixed words, the MESSAGES preference group), opening
  /support/chats/<id>, unless the pro has the chat open or a push for this chat went out to them
  within CHAT_PUSH_COOLDOWN_SECONDS. Presence is the job chat's store (chat.presence) on its own
  prefix, `support_chat`, keyed by the chat and the pro: the pro's thread read and read-marker
  calls mark them present (CHAT_PRESENCE_SECONDS), and that ends the cooldown. Presence fails
  toward the push, and the queueing (notifications.events) logs and drops its own errors.

Never logged: an address, a subject or a body. Logs carry the chat's and the message's ids.
"""

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Final

from fastapi import Depends, Request

from app.config import Settings, get_app_settings
from app.email_layout import SenderIdentity
from app.integrations.email import (
    EmailRefusedError,
    EmailSender,
    EmailUnavailableError,
    get_email_sender,
)
from app.modules.chat.presence import ChatPresence, PushClaim, RedisChatPresence
from app.modules.notifications.events import push_support_chat_message
from app.modules.support_chat.email_copy import CHAT_REQUESTED, chat_requested_email
from app.queue import JobQueue, get_job_queue

logger = logging.getLogger(__name__)

# The support chat's presence keys: `support_chat:present:<chat id>:<pro id>` and
# `support_chat:pushed:<chat id>:<pro id>`, apart from a job chat's `chat:` keys.
PRESENCE_PREFIX: Final = "support_chat"


@dataclass(frozen=True)
class ChatRequestAlert:
    """Where the BDC's alert goes (None: nowhere), in which language, and the footer's sender."""

    address: str | None
    locale: str
    sender: SenderIdentity

    @classmethod
    def from_settings(cls, settings: Settings) -> "ChatRequestAlert":
        return cls(
            address=settings.bdc_alert_email,
            locale=settings.bdc_alert_locale,
            sender=SenderIdentity.from_settings(settings),
        )


class SupportChatNotifier:
    def __init__(
        self,
        presence: ChatPresence,
        queue: JobQueue,
        *,
        email: Callable[[], EmailSender],
        alert: ChatRequestAlert,
        enqueue_timeout_seconds: float,
    ) -> None:
        """`email` builds the email account only when an alert is to go, so a setup without one
        still serves every chat route."""
        self._presence = presence
        self._queue = queue
        self._email = email
        self._alert = alert
        self._timeout = enqueue_timeout_seconds

    async def requested(self, chat_id: uuid.UUID) -> None:
        """The BDC's email for a chat request that committed. Never raises."""
        extra = {"chat_id": str(chat_id)}
        if self._alert.address is None:
            logger.info("support_chat_alert_skipped", extra={**extra, "reason": "no_address"})
            return
        try:
            sender = self._email()
        except RuntimeError:
            logger.error(
                "support_chat_alert_unavailable", extra={**extra, "reason": "email_not_configured"}
            )
            return
        content = chat_requested_email(self._alert.locale, sender=self._alert.sender)
        try:
            # One email per chat, however many times the provider is asked.
            await sender.send(
                self._alert.address,
                content.subject,
                content.text,
                content.html,
                idempotency_key=f"{CHAT_REQUESTED}:{chat_id}",
            )
        except EmailUnavailableError as error:
            # Refused: certainly not sent. Unknown: it may have gone; the key keeps it to one.
            reason = "refused" if isinstance(error, EmailRefusedError) else "unknown"
            logger.error("support_chat_alert_unavailable", extra={**extra, "reason": reason})
            return
        logger.info("support_chat_alert_sent", extra=extra)

    async def seen(self, chat_id: uuid.UUID, pro_user_id: uuid.UUID) -> None:
        """The pro has their chat open (they read the thread or moved their marker)."""
        await self._presence.seen(chat_id, pro_user_id)

    async def team_message(
        self, chat_id: uuid.UUID, message_id: uuid.UUID, pro_user_id: uuid.UUID
    ) -> None:
        """One push to the pro for the team's committed message, unless they have the chat
        open or one went out to them for this chat within the cooldown. Never raises."""
        claim = await self._presence.claim_push(chat_id, pro_user_id)
        if claim is not PushClaim.PUSH:
            logger.info(
                "support_chat_push_skipped",
                extra={
                    "chat_id": str(chat_id),
                    "message_id": str(message_id),
                    "reason": claim.value,
                },
            )
            return
        await push_support_chat_message(
            self._queue,
            pro_user_id=pro_user_id,
            chat_message_id=message_id,
            chat_id=chat_id,
            timeout_seconds=self._timeout,
        )


def get_support_chat_presence(
    request: Request, settings: Annotated[Settings, Depends(get_app_settings)]
) -> ChatPresence:
    """FastAPI dependency: the job chat's presence rules and timings on the app's Redis, under
    the support chat's prefix (created at startup; tests override)."""
    return RedisChatPresence(
        request.app.state.redis,
        presence_seconds=settings.chat_presence_seconds,
        cooldown_seconds=settings.chat_push_cooldown_seconds,
        timeout_seconds=settings.rate_limit_timeout_seconds,
        prefix=PRESENCE_PREFIX,
        id_field="chat_id",
    )


def get_support_chat_notifier(
    request: Request,
    presence: Annotated[ChatPresence, Depends(get_support_chat_presence)],
    queue: Annotated[JobQueue, Depends(get_job_queue)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> SupportChatNotifier:
    """FastAPI dependency: presence and the push queue on the app's Redis, and the app's email
    account (built on first use, get_email_sender)."""
    return SupportChatNotifier(
        presence,
        queue,
        email=lambda: get_email_sender(request),
        alert=ChatRequestAlert.from_settings(settings),
        enqueue_timeout_seconds=settings.job_enqueue_timeout_seconds,
    )
