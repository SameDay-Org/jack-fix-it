"""The transactional pushes a feature sends after its commit (D10.4, #55): one function each.

Each one queues the push (enqueue_push) and never fails the action it announces: the action
is already committed, so a Redis error or a timeout is logged with ids only and dropped. So is
an invalid message (#328: a bad message id or an unknown catalog key), a bug in the caller that
must not turn a done action into an error. The message id is the event's own id, so announcing
the same event twice sends it once. Whether the user is active, and in which language, the
worker decides at send time (push_tasks).
"""

import logging
import uuid
from collections.abc import Mapping

from redis.exceptions import RedisError

from app.modules.notifications.service import InvalidPushError, enqueue_push
from app.queue import JobQueue

logger = logging.getLogger(__name__)


async def push_new_request(
    queue: JobQueue,
    *,
    pro_user_id: uuid.UUID,
    dispatch_id: uuid.UUID,
    public_code: str,
    timeout_seconds: float,
) -> None:
    """To a pro, for a request dispatched to them (#48); opens the opportunity (#49)."""
    await _push(
        queue,
        pro_user_id,
        message_id=f"dispatch:{dispatch_id}",
        kind="new_request",
        params={"public_code": public_code},
        deep_link=f"/opportunities/{dispatch_id}",
        timeout_seconds=timeout_seconds,
    )


async def push_request_cancelled(
    queue: JobQueue,
    *,
    pro_user_id: uuid.UUID,
    dispatch_id: uuid.UUID,
    public_code: str,
    timeout_seconds: float,
) -> None:
    """To a pro whose offer or pending quote closed because the customer cancelled the
    request before accepting a quote: one per offer, so the dispatch names the message. Opens
    their home: the opportunity answers 404 now."""
    await _push(
        queue,
        pro_user_id,
        message_id=f"request_cancelled:{dispatch_id}",
        kind="request_cancelled",
        params={"public_code": public_code},
        deep_link="/",
        timeout_seconds=timeout_seconds,
    )


async def push_new_quote(
    queue: JobQueue,
    *,
    customer_id: uuid.UUID,
    quote_id: uuid.UUID,
    request_id: uuid.UUID,
    public_code: str,
    timeout_seconds: float,
) -> None:
    """To the customer, for a quote a pro sent on their request (#50); opens the request."""
    await _push(
        queue,
        customer_id,
        message_id=f"quote:{quote_id}",
        kind="new_quote",
        params={"public_code": public_code},
        deep_link=f"/requests/{request_id}",
        timeout_seconds=timeout_seconds,
    )


async def push_quote_accepted(
    queue: JobQueue,
    *,
    pro_user_id: uuid.UUID,
    quote_id: uuid.UUID,
    public_code: str,
    timeout_seconds: float,
) -> None:
    """To a pro, for their quote the customer accepted (#189); opens their home (#338).

    Not their opportunity: it answers 404 once quoted. Not their job: it is created when the
    customer's payment succeeds (#61), and job_scheduled then opens it. Home lists that job
    under the pro's jobs once it exists."""
    await _push(
        queue,
        pro_user_id,
        message_id=f"quote_accepted:{quote_id}",
        kind="quote_accepted",
        params={"public_code": public_code},
        deep_link="/",
        timeout_seconds=timeout_seconds,
    )


# The job's steps (#65). Each happens once per job (the state machine has one edge into each),
# so the job's id and the step name the event: a retried request or Stripe event sends once.


async def push_job_booked(
    queue: JobQueue,
    *,
    customer_id: uuid.UUID,
    job_id: uuid.UUID,
    request_id: uuid.UUID,
    public_code: str,
    timeout_seconds: float,
) -> None:
    """To the customer, once their payment created the job (#61); opens their job (#64)."""
    await _job_push(
        queue, customer_id, "job_booked", job_id, request_id, public_code, timeout_seconds
    )


async def push_job_scheduled(
    queue: JobQueue,
    *,
    pro_user_id: uuid.UUID,
    job_id: uuid.UUID,
    public_code: str,
    timeout_seconds: float,
) -> None:
    """To the pro, once the customer's payment created their job (#61); opens the job (#63)."""
    await _push(
        queue,
        pro_user_id,
        message_id=f"job_scheduled:{job_id}",
        kind="job_scheduled",
        params={"public_code": public_code},
        deep_link=f"/jobs/{job_id}",
        timeout_seconds=timeout_seconds,
    )


async def push_job_on_the_way(
    queue: JobQueue,
    *,
    customer_id: uuid.UUID,
    job_id: uuid.UUID,
    request_id: uuid.UUID,
    public_code: str,
    timeout_seconds: float,
) -> None:
    """To the customer, when the pro taps On my way (#63). The copy points to the app for the
    arrival code and the ETA: neither is in the push. An ETA update sends nothing."""
    await _job_push(
        queue, customer_id, "job_on_the_way", job_id, request_id, public_code, timeout_seconds
    )


async def push_job_checked_in(
    queue: JobQueue,
    *,
    customer_id: uuid.UUID,
    job_id: uuid.UUID,
    request_id: uuid.UUID,
    public_code: str,
    timeout_seconds: float,
) -> None:
    """To the customer, when the pro checks in with the arrival code (#63)."""
    await _job_push(
        queue, customer_id, "job_checked_in", job_id, request_id, public_code, timeout_seconds
    )


async def push_job_started(
    queue: JobQueue,
    *,
    customer_id: uuid.UUID,
    job_id: uuid.UUID,
    request_id: uuid.UUID,
    public_code: str,
    timeout_seconds: float,
) -> None:
    """To the customer, when the pro starts the job (#63)."""
    await _job_push(
        queue, customer_id, "job_started", job_id, request_id, public_code, timeout_seconds
    )


async def push_job_done(
    queue: JobQueue,
    *,
    customer_id: uuid.UUID,
    job_id: uuid.UUID,
    request_id: uuid.UUID,
    public_code: str,
    timeout_seconds: float,
) -> None:
    """To the customer, when the pro marks the job done (#298): asks them to take a look. The
    confirmation itself is #66."""
    await _job_push(
        queue, customer_id, "job_done", job_id, request_id, public_code, timeout_seconds
    )


async def push_job_confirmed(
    queue: JobQueue,
    *,
    pro_user_id: uuid.UUID,
    job_id: uuid.UUID,
    public_code: str,
    timeout_seconds: float,
) -> None:
    """To the pro, once the job is confirmed: by its customer (#66) or by the system after the
    confirmation window (#67). One edge into confirmed, so one message id for both: whichever
    confirms, the pro hears once. Opens the job (#63)."""
    await _push(
        queue,
        pro_user_id,
        message_id=f"job_confirmed:{job_id}",
        kind="job_confirmed",
        params={"public_code": public_code},
        deep_link=f"/jobs/{job_id}",
        timeout_seconds=timeout_seconds,
    )


async def push_job_disputed(
    queue: JobQueue,
    *,
    pro_user_id: uuid.UUID,
    job_id: uuid.UUID,
    public_code: str,
    timeout_seconds: float,
) -> None:
    """To the pro, once the customer reported a problem with the job (#75): one dispute per
    job, so one message id. Opens the job, where the pro reads the report and replies."""
    await _push(
        queue,
        pro_user_id,
        message_id=f"job_disputed:{job_id}",
        kind="job_disputed",
        params={"public_code": public_code},
        deep_link=f"/jobs/{job_id}",
        timeout_seconds=timeout_seconds,
    )


async def push_job_cancelled_by_customer(
    queue: JobQueue,
    *,
    pro_user_id: uuid.UUID,
    job_id: uuid.UUID,
    public_code: str,
    timeout_seconds: float,
) -> None:
    """To the pro, once the customer cancelled the job (#69): one cancel per job, so one
    message id. Opens the job."""
    await _push(
        queue,
        pro_user_id,
        message_id=f"job_cancelled_by_customer:{job_id}",
        kind="job_cancelled_by_customer",
        params={"public_code": public_code},
        deep_link=f"/jobs/{job_id}",
        timeout_seconds=timeout_seconds,
    )


async def push_job_cancelled_by_pro(
    queue: JobQueue,
    *,
    customer_id: uuid.UUID,
    job_id: uuid.UUID,
    request_id: uuid.UUID,
    public_code: str,
    timeout_seconds: float,
) -> None:
    """To the customer, once their pro cancelled the job (#69): the whole payment goes back,
    in neutral words with no timing promised, and a new request is theirs to start. One cancel
    per job, so one message id. Opens the job of their request."""
    await _job_push(
        queue,
        customer_id,
        "job_cancelled_by_pro",
        job_id,
        request_id,
        public_code,
        timeout_seconds,
    )


async def push_job_cancelled(
    queue: JobQueue,
    *,
    customer_id: uuid.UUID,
    job_id: uuid.UUID,
    request_id: uuid.UUID,
    public_code: str,
    timeout_seconds: float,
) -> None:
    """To the customer, once they cancelled their job (#69): the refund in neutral words, no
    timing promised. Opens the job of their request."""
    await _job_push(
        queue, customer_id, "job_cancelled", job_id, request_id, public_code, timeout_seconds
    )


async def push_dispute_refunded(
    queue: JobQueue,
    *,
    customer_id: uuid.UUID,
    job_id: uuid.UUID,
    request_id: uuid.UUID,
    public_code: str,
    timeout_seconds: float,
) -> None:
    """To the customer, once an admin refunded their payment in full (#76): one resolution per job.
    Opens the job of their request."""
    await _job_push(
        queue, customer_id, "dispute_refunded", job_id, request_id, public_code, timeout_seconds
    )


async def push_dispute_partly_refunded(
    queue: JobQueue,
    *,
    customer_id: uuid.UUID,
    job_id: uuid.UUID,
    request_id: uuid.UUID,
    public_code: str,
    timeout_seconds: float,
) -> None:
    """To the customer, once an admin refunded part of their payment (#76): one resolution per job.
    Opens the job of their request."""
    await _job_push(
        queue,
        customer_id,
        "dispute_partly_refunded",
        job_id,
        request_id,
        public_code,
        timeout_seconds,
    )


async def push_dispute_closed(
    queue: JobQueue,
    *,
    customer_id: uuid.UUID,
    job_id: uuid.UUID,
    request_id: uuid.UUID,
    public_code: str,
    timeout_seconds: float,
) -> None:
    """To the customer, once an admin closed their report with the payment released to the pro
    (#76): one resolution per job. Opens the job of their request."""
    await _job_push(
        queue, customer_id, "dispute_closed", job_id, request_id, public_code, timeout_seconds
    )


async def push_dispute_payout_released(
    queue: JobQueue,
    *,
    pro_user_id: uuid.UUID,
    job_id: uuid.UUID,
    public_code: str,
    timeout_seconds: float,
) -> None:
    """To the pro, once an admin released their payout in full (#76): one resolution per job. Opens
    the job."""
    await _push(
        queue,
        pro_user_id,
        message_id=f"dispute_payout_released:{job_id}",
        kind="dispute_payout_released",
        params={"public_code": public_code},
        deep_link=f"/jobs/{job_id}",
        timeout_seconds=timeout_seconds,
    )


async def push_dispute_payout_partly_released(
    queue: JobQueue,
    *,
    pro_user_id: uuid.UUID,
    job_id: uuid.UUID,
    public_code: str,
    timeout_seconds: float,
) -> None:
    """To the pro, once an admin released part of their payout (#76): one resolution per job. Opens
    the job."""
    await _push(
        queue,
        pro_user_id,
        message_id=f"dispute_payout_partly_released:{job_id}",
        kind="dispute_payout_partly_released",
        params={"public_code": public_code},
        deep_link=f"/jobs/{job_id}",
        timeout_seconds=timeout_seconds,
    )


async def push_dispute_payout_refunded(
    queue: JobQueue,
    *,
    pro_user_id: uuid.UUID,
    job_id: uuid.UUID,
    public_code: str,
    timeout_seconds: float,
) -> None:
    """To the pro, once an admin refunded the customer in full: no payout (#76): one resolution per
    job. Opens the job."""
    await _push(
        queue,
        pro_user_id,
        message_id=f"dispute_payout_refunded:{job_id}",
        kind="dispute_payout_refunded",
        params={"public_code": public_code},
        deep_link=f"/jobs/{job_id}",
        timeout_seconds=timeout_seconds,
    )


async def push_booking_not_completed(
    queue: JobQueue,
    *,
    customer_id: uuid.UUID,
    payment_id: uuid.UUID,
    request_id: uuid.UUID,
    public_code: str,
    timeout_seconds: float,
) -> None:
    """To the customer, when a canceled payment reopened their request's quotes (#61, #297);
    opens the request. A payment is canceled once: its id names the event."""
    await _push(
        queue,
        customer_id,
        message_id=f"booking_not_completed:{payment_id}",
        kind="booking_not_completed",
        params={"public_code": public_code},
        deep_link=f"/requests/{request_id}",
        timeout_seconds=timeout_seconds,
    )


async def push_payouts_enabled(
    queue: JobQueue,
    *,
    pro_user_id: uuid.UUID,
    stripe_event_id: str,
    timeout_seconds: float,
) -> None:
    """To an approved pro, once Stripe enabled their payouts (#280): from now on they receive
    requests. Named by the Stripe event that turned payouts on, so that event announces once;
    opens home, where their opportunities show."""
    await _push(
        queue,
        pro_user_id,
        message_id=f"payouts_enabled:{stripe_event_id}",
        kind="payouts_enabled",
        params={},
        deep_link="/",
        timeout_seconds=timeout_seconds,
    )


async def push_chat_message_to_customer(
    queue: JobQueue,
    *,
    customer_id: uuid.UUID,
    chat_message_id: uuid.UUID,
    request_id: uuid.UUID,
    public_code: str,
    timeout_seconds: float,
) -> None:
    """To the customer, for a new message of their job's pro they are not reading (#73 part 1,
    chat.notify): the message's id, so announcing it twice pushes once. The job's code only,
    never the text. Opens the job of their request (#64), where the chat shows its unread count.
    """
    await _push(
        queue,
        customer_id,
        message_id=f"chat_message:{chat_message_id}",
        kind="chat_message",
        params={"public_code": public_code},
        deep_link=f"/requests/{request_id}/job/chat",
        timeout_seconds=timeout_seconds,
    )


async def push_chat_message_to_pro(
    queue: JobQueue,
    *,
    pro_user_id: uuid.UUID,
    chat_message_id: uuid.UUID,
    job_id: uuid.UUID,
    public_code: str,
    timeout_seconds: float,
) -> None:
    """To the pro, for a new message of the job's customer they are not reading (#73 part 1),
    as push_chat_message_to_customer. Opens the job (#63), where the chat shows its unread
    count."""
    await _push(
        queue,
        pro_user_id,
        message_id=f"chat_message:{chat_message_id}",
        kind="chat_message",
        params={"public_code": public_code},
        deep_link=f"/jobs/{job_id}/chat",
        timeout_seconds=timeout_seconds,
    )


async def push_support_chat_message(
    queue: JobQueue,
    *,
    pro_user_id: uuid.UUID,
    chat_message_id: uuid.UUID,
    chat_id: uuid.UUID,
    timeout_seconds: float,
) -> None:
    """To the pro, for a new message of the team in their live support chat they are not reading
    (#737, support_chat.notify): the message's id, so announcing it twice pushes once. Fixed words
    only: never the text, the subject or who on the team wrote it. Opens the conversation."""
    await _push(
        queue,
        pro_user_id,
        message_id=f"support_chat_message:{chat_message_id}",
        kind="support_chat_message",
        params={},
        deep_link=f"/support/chats/{chat_id}",
        timeout_seconds=timeout_seconds,
    )


async def push_support_reply(
    queue: JobQueue,
    *,
    writer_id: uuid.UUID,
    reply_id: uuid.UUID,
    ticket_id: uuid.UUID,
    timeout_seconds: float,
) -> None:
    """To the customer or the pro who wrote a support ticket, for the team's answer (#783,
    support.replies), named by the reply's id. Only the request that wrote the answer calls it:
    the worker forgets an id after PUSH_TICKET_TTL_SECONDS and would then push it again. Fixed
    words only: never the text, the topic or who on the team wrote it. Opens the ticket."""
    await _push(
        queue,
        writer_id,
        message_id=f"support_reply:{reply_id}",
        kind="support_reply",
        params={},
        deep_link=f"/support/tickets/{ticket_id}",
        timeout_seconds=timeout_seconds,
    )


async def push_tip_received(
    queue: JobQueue,
    *,
    pro_user_id: uuid.UUID,
    tip_id: uuid.UUID,
    job_id: uuid.UUID,
    public_code: str,
    timeout_seconds: float,
) -> None:
    """To the pro, once the customer's tip on the job succeeded (#273): a tip succeeds once, so
    one message id per tip. Neither the customer's name nor the amount (a lock screen shows the
    push). Opens the job."""
    await _push(
        queue,
        pro_user_id,
        message_id=f"tip_received:{tip_id}",
        kind="tip_received",
        params={"public_code": public_code},
        deep_link=f"/jobs/{job_id}",
        timeout_seconds=timeout_seconds,
    )


async def _job_push(
    queue: JobQueue,
    customer_id: uuid.UUID,
    kind: str,
    job_id: uuid.UUID,
    request_id: uuid.UUID,
    public_code: str,
    timeout_seconds: float,
) -> None:
    """A job step to the customer: opens the job of their request (#64)."""
    await _push(
        queue,
        customer_id,
        message_id=f"{kind}:{job_id}",
        kind=kind,
        params={"public_code": public_code},
        deep_link=f"/requests/{request_id}/job",
        timeout_seconds=timeout_seconds,
    )


async def _push(
    queue: JobQueue,
    user_id: uuid.UUID,
    *,
    message_id: str,
    kind: str,
    params: Mapping[str, str],
    deep_link: str,
    timeout_seconds: float,
) -> None:
    try:
        await enqueue_push(
            queue,
            user_id,
            message_id=message_id,
            title_key=f"push.{kind}.title",
            body_key=f"push.{kind}.body",
            params=params,
            deep_link=deep_link,
            timeout_seconds=timeout_seconds,
        )
    except (RedisError, OSError):  # TimeoutError is an OSError
        # The message id is the event's kind and id: ids only.
        logger.error(
            "push_enqueue_failed", extra={"user_id": str(user_id), "message_id": message_id}
        )
    except InvalidPushError as error:
        # Raised before anything is queued. Its text is a fixed reason ("message_id", "unknown
        # catalog key", ...); the params and the deep link stay out of the log.
        logger.error(
            "push_invalid",
            extra={"user_id": str(user_id), "message_id": message_id, "reason": str(error)},
        )
