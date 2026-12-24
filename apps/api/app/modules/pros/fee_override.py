"""Who may set which fee override on a pro (#716, fee override part 2; decided by Cesar on
2026-12-17).

The override itself (the column, its place in the rate order) is #715's. This is the policy
of its one writer, the staff route (pros/fee_override_service.py):

- an agent (the BDC) sets 500 to 1500 basis points, and changes or clears only an override
  that is empty or already in that range: one outside it is an admin's to change;
- an admin sets 0 to 2500 and changes or clears any;
- no other role sets one.

The ranges are policy, not the column's domain (its CHECK is the basis-point domain, 0 to
10000), so changing one needs no migration. The maximum is enforced here, in code, for every
role (#837 Vault N3): at 10000 the pro's payout is 0, and a job without a payout can neither
be transferred nor have its dispute resolved.

Before raising a limit (the tracker, #720): Terms 7.2 and Pro Agreement 4.3 publish a 15%
standard fee, so a rate above 1500 contradicts the published text until it is revised (#684);
and the platform absorbs Stripe's card fee, so a rate below about 300 loses money on a job.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from app.modules.users.types import UserRole

# A tenth of a percent: the panel shows one decimal.
FEE_OVERRIDE_STEP_BPS: Final = 10
# Why, as the staff member typed it, counted once its contact details are masked.
FEE_OVERRIDE_REASON_MIN_LENGTH: Final = 10
FEE_OVERRIDE_REASON_MAX_LENGTH: Final = 300


@dataclass(frozen=True)
class FeeOverrideLimits:
    """The override values a role may set, in basis points, and whether it may change or
    clear one that is outside them."""

    min_bps: int
    max_bps: int
    changes_any: bool

    def holds(self, bps: int) -> bool:
        return self.min_bps <= bps <= self.max_bps


AGENT_FEE_OVERRIDE: Final = FeeOverrideLimits(min_bps=500, max_bps=1500, changes_any=False)
ADMIN_FEE_OVERRIDE: Final = FeeOverrideLimits(min_bps=0, max_bps=2500, changes_any=True)
_LIMITS: Final[Mapping[UserRole, FeeOverrideLimits]] = {
    UserRole.AGENT: AGENT_FEE_OVERRIDE,
    UserRole.ADMIN: ADMIN_FEE_OVERRIDE,
}
# What the route's body accepts before the role is known: the widest role's range.
FEE_OVERRIDE_MIN_BPS: Final = min(limits.min_bps for limits in _LIMITS.values())
FEE_OVERRIDE_MAX_BPS: Final = max(limits.max_bps for limits in _LIMITS.values())


def limits_for(role: UserRole) -> FeeOverrideLimits | None:
    """What an account of this role may set; None for a role that sets no override."""
    return _LIMITS.get(role)


def may_change(role: UserRole, current: int | None, new: int | None) -> bool:
    """Whether an account of `role` may replace the stored override `current` with `new`
    (None: no override, so a `new` of None clears). The same value again is judged like any
    other: an agent may not even repeat a value outside their range."""
    limits = limits_for(role)
    if limits is None:
        return False
    if new is not None and not limits.holds(new):
        return False
    return limits.changes_any or current is None or limits.holds(current)
