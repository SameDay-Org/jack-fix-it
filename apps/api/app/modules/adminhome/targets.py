"""How long a row on the panel's home board may wait before its card marks it urgent (#777).

The one place the targets are read: the service takes them from here and the response carries
them (`target_seconds`), so the page has none of its own. They are settings (HOME_*, with the
values Cesar set on 2026-12-20 as defaults), never literals in the code. A card that is not
named here has no target: its rows carry no badge.
"""

from dataclasses import dataclass
from datetime import timedelta

from app.config import Settings
from app.modules.adminhome.schemas import HomeCardKey


@dataclass(frozen=True)
class HomeTargets:
    # A request nobody claimed (HOME_QUEUE_TARGET_MINUTES).
    queue: timedelta
    # An open dispute (HOME_DISPUTE_TARGET_HOURS).
    dispute: timedelta
    # A support ticket not closed (HOME_TICKET_TARGET_HOURS).
    ticket: timedelta
    # A pro waiting for the team's decision (HOME_PRO_PENDING_TARGET_HOURS).
    pro_pending: timedelta

    @classmethod
    def from_settings(cls, settings: Settings) -> "HomeTargets":
        return cls(
            queue=timedelta(minutes=settings.home_queue_target_minutes),
            dispute=timedelta(hours=settings.home_dispute_target_hours),
            ticket=timedelta(hours=settings.home_ticket_target_hours),
            pro_pending=timedelta(hours=settings.home_pro_pending_target_hours),
        )

    def of(self, key: HomeCardKey) -> timedelta | None:
        """The card's target; None for a card that has none."""
        return {
            HomeCardKey.REQUESTS_WAITING: self.queue,
            HomeCardKey.DISPUTES_OPEN: self.dispute,
            HomeCardKey.SUPPORT_OPEN: self.ticket,
            HomeCardKey.PROS_PENDING: self.pro_pending,
        }.get(key)
