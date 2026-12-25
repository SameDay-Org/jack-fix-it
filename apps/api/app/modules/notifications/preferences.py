"""Notification preference groups (D13, #217): what a user may turn off, per channel.

The registry lives in code: each group's channels, its default and whether it is locked. The
table `notification_preferences` keeps only the pairs a user changed, so a new group or a new
default needs no data migration. A locked group (account and security) is always on.

Pushes are checked when the worker sends them (push_tasks.send_push), so a change made after
an event was queued is honored. Every catalog kind except `test` maps to one group (KIND_GROUP);
a test fails when a kind has none. Email and SMS have a preference only: nothing optional is
sent by those channels yet.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Final


class PreferenceGroup(StrEnum):
    JOB_UPDATES = "job_updates"
    # A job's chat (#73), the team's live chat (#737) and answers (#783): apart from steps.
    MESSAGES = "messages"
    QUOTES_AND_OPPORTUNITIES = "quotes_and_opportunities"
    REMINDERS = "reminders"
    MARKETING = "marketing"
    ACCOUNT_AND_SECURITY = "account_and_security"


class Channel(StrEnum):
    PUSH = "push"
    EMAIL = "email"
    SMS = "sms"


@dataclass(frozen=True)
class GroupSpec:
    group: PreferenceGroup
    channels: tuple[Channel, ...]
    default: bool
    locked: bool  # always on: the user cannot turn it off


# In the order GET returns them.
PREFERENCE_GROUPS: Final[tuple[GroupSpec, ...]] = (
    GroupSpec(PreferenceGroup.JOB_UPDATES, (Channel.PUSH,), default=True, locked=False),
    GroupSpec(PreferenceGroup.MESSAGES, (Channel.PUSH,), default=True, locked=False),
    GroupSpec(
        PreferenceGroup.QUOTES_AND_OPPORTUNITIES, (Channel.PUSH,), default=True, locked=False
    ),
    GroupSpec(PreferenceGroup.REMINDERS, (Channel.PUSH,), default=True, locked=False),
    GroupSpec(
        PreferenceGroup.MARKETING, (Channel.PUSH, Channel.EMAIL), default=False, locked=False
    ),
    GroupSpec(
        PreferenceGroup.ACCOUNT_AND_SECURITY,
        (Channel.PUSH, Channel.EMAIL, Channel.SMS),
        default=True,
        locked=True,
    ),
)
SPECS: Final[Mapping[PreferenceGroup, GroupSpec]] = MappingProxyType(
    {spec.group: spec for spec in PREFERENCE_GROUPS}
)

# The push kind (catalog key `push.<kind>.title|body`) to the group that can mute it.
TEST_KIND: Final = "test"  # never muted
KIND_GROUP: Final[Mapping[str, PreferenceGroup]] = MappingProxyType(
    {
        "new_request": PreferenceGroup.QUOTES_AND_OPPORTUNITIES,  # to a pro
        "new_quote": PreferenceGroup.QUOTES_AND_OPPORTUNITIES,  # to a customer
        # A request its customer cancelled before accepting a quote: the pro's offer is gone.
        "request_cancelled": PreferenceGroup.QUOTES_AND_OPPORTUNITIES,  # to a pro
        "quote_accepted": PreferenceGroup.JOB_UPDATES,  # to a pro
        # The job's steps (#65): transactional, so job updates.
        "job_booked": PreferenceGroup.JOB_UPDATES,  # to a customer
        "job_scheduled": PreferenceGroup.JOB_UPDATES,  # to a pro
        "job_on_the_way": PreferenceGroup.JOB_UPDATES,  # to a customer
        "job_checked_in": PreferenceGroup.JOB_UPDATES,  # to a customer
        "job_started": PreferenceGroup.JOB_UPDATES,  # to a customer
        "job_done": PreferenceGroup.JOB_UPDATES,  # to a customer
        "job_confirmed": PreferenceGroup.JOB_UPDATES,  # to a pro (#66, #67)
        "job_disputed": PreferenceGroup.JOB_UPDATES,  # to a pro (#75)
        # A job cancelled by its customer (#69).
        "job_cancelled_by_customer": PreferenceGroup.JOB_UPDATES,  # to a pro
        "job_cancelled": PreferenceGroup.JOB_UPDATES,  # to a customer
        "job_cancelled_by_pro": PreferenceGroup.JOB_UPDATES,  # to a customer (#69)
        # A dispute's resolution (#76): one kind per decision and side.
        "dispute_refunded": PreferenceGroup.JOB_UPDATES,  # to a customer
        "dispute_partly_refunded": PreferenceGroup.JOB_UPDATES,  # to a customer
        "dispute_closed": PreferenceGroup.JOB_UPDATES,  # to a customer
        "dispute_payout_released": PreferenceGroup.JOB_UPDATES,  # to a pro
        "dispute_payout_partly_released": PreferenceGroup.JOB_UPDATES,  # to a pro
        "dispute_payout_refunded": PreferenceGroup.JOB_UPDATES,  # to a pro
        # A canceled payment reopened the request's quotes: about the booking, not a new quote.
        "booking_not_completed": PreferenceGroup.JOB_UPDATES,  # to a customer
        # Stripe enabled an approved pro's payouts (#280): about their account.
        "payouts_enabled": PreferenceGroup.ACCOUNT_AND_SECURITY,  # to a pro
        # A new chat message (#73), to either side: its own group, so a user can mute the chat
        # and keep the job's steps (Foreman 2026-11-20).
        "chat_message": PreferenceGroup.MESSAGES,
        # A new message of the team in a pro's live support chat (#737): a chat, so messages.
        "support_chat_message": PreferenceGroup.MESSAGES,  # to a pro
        # The team's answer to a support ticket (#783): the team's words to one person, as above.
        "support_reply": PreferenceGroup.MESSAGES,  # to a customer or a pro
        # A tip the customer paid on a confirmed job (#273): about the job.
        "tip_received": PreferenceGroup.JOB_UPDATES,  # to a pro
    }
)


def push_kind(catalog_key: str) -> str:
    """`push.new_quote.title` -> `new_quote`."""
    return catalog_key.split(".")[1]


def group_of_push(title_key: str) -> PreferenceGroup | None:
    """The group whose push preference mutes this message; None for `test`, never muted."""
    kind = push_kind(title_key)
    return None if kind == TEST_KIND else KIND_GROUP[kind]


def has_channel(group: PreferenceGroup, channel: Channel) -> bool:
    return channel in SPECS[group].channels
