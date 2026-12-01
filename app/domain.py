"""Pure timing model for the two-camera relay judge.

Clock convention
----------------
Camera B's reading is modelled as::

    t_B = t_A + delta

where ``delta`` is a single, unknown, constant offset (in whole milliseconds).
A flash seen by camera A over the inclusive interval ``[a_from_ms, a_to_ms]``
and timestamped by camera B at ``b_ms`` is only consistent with an offset for
which some instant ``t_A`` in A's interval maps onto ``b_ms``::

    delta = b_ms - t_A,  t_A in [a_from_ms, a_to_ms]
    =>  delta in [b_ms - a_to_ms, b_ms - a_from_ms]

The feasible offset set of a group of sync points is the intersection of those
intervals.  Every handover verdict is computed against the *whole* feasible
set, because the true (fixed) offset may be any value in it.

All arithmetic is done on integers.  Every interval is inclusive of both
endpoints.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Sequence


class Verdict(str, Enum):
    """A verdict the referee may publish."""

    IN_ZONE = "in_zone"
    OUT_OF_ZONE = "out_of_zone"


@dataclass(frozen=True)
class SyncPoint:
    """One flash: an interval on camera A and a timestamp on camera B."""

    a_from_ms: int
    a_to_ms: int
    b_ms: int


@dataclass(frozen=True)
class Handover:
    """One baton pass: camera A's in-zone period and camera B's pass time."""

    zone_a_from_ms: int
    zone_a_to_ms: int
    handover_b_ms: int


@dataclass(frozen=True)
class OffsetRange:
    """Inclusive range of feasible offsets, delta = t_B - t_A."""

    from_ms: int
    to_ms: int


class NoCommonOffset(Exception):
    """The sync points admit no single offset consistent with all of them."""

    def __init__(self, lower_bound_ms: int, upper_bound_ms: int) -> None:
        self.lower_bound_ms = lower_bound_ms
        self.upper_bound_ms = upper_bound_ms
        super().__init__(
            "sync points have no common offset: "
            f"required delta in [{lower_bound_ms}, {upper_bound_ms}] is empty"
        )


# Pending reasons surfaced to the referee (never publishable).
NO_SYNC_POINTS = "no_sync_points"
NO_COMMON_OFFSET = "no_common_offset"
POSSIBLE_TIMES_STRADDLE_BOUNDARY = "possible_times_straddle_zone_boundary"


@dataclass(frozen=True)
class Determination:
    """What the evidence currently allows the referee to conclude."""

    verdict: Verdict | None
    reason: str | None
    possible_handover_a_from_ms: int | None
    possible_handover_a_to_ms: int | None

    @property
    def publishable(self) -> bool:
        return self.verdict is not None


def solve_offset(points: Sequence[SyncPoint]) -> OffsetRange:
    """Intersect every sync-point constraint.

    Raises ``NoCommonOffset`` when the intersection is empty.  Requires at
    least one sync point (a race must record at least one).
    """

    if not points:
        raise ValueError("at least one sync point is required")

    lower = max(point.b_ms - point.a_to_ms for point in points)
    upper = min(point.b_ms - point.a_from_ms for point in points)
    if lower > upper:
        raise NoCommonOffset(lower, upper)
    return OffsetRange(from_ms=lower, to_ms=upper)


def determine(
    handover: Handover,
    offset: OffsetRange | None,
    unavailable_reason: str = NO_SYNC_POINTS,
) -> Determination:
    """Decide whether every possible pass instant is inside or outside the zone.

    Under offset ``delta`` the pass instant on camera A's clock is
    ``handover_b_ms - delta``.  As ``delta`` ranges over ``[d_lo, d_hi]`` the
    possible pass instants range over::

        [handover_b_ms - d_hi, handover_b_ms - d_lo]

    The referee may publish only when that whole inclusive range lies inside
    A's in-zone period, or lies completely outside it.  Anything else is left
    for review.
    """

    if offset is None:
        return Determination(
            verdict=None,
            reason=unavailable_reason,
            possible_handover_a_from_ms=None,
            possible_handover_a_to_ms=None,
        )

    possible_from = handover.handover_b_ms - offset.to_ms
    possible_to = handover.handover_b_ms - offset.from_ms

    if (
        possible_from >= handover.zone_a_from_ms
        and possible_to <= handover.zone_a_to_ms
    ):
        return Determination(
            verdict=Verdict.IN_ZONE,
            reason=None,
            possible_handover_a_from_ms=possible_from,
            possible_handover_a_to_ms=possible_to,
        )

    if possible_to < handover.zone_a_from_ms or possible_from > handover.zone_a_to_ms:
        return Determination(
            verdict=Verdict.OUT_OF_ZONE,
            reason=None,
            possible_handover_a_from_ms=possible_from,
            possible_handover_a_to_ms=possible_to,
        )

    return Determination(
        verdict=None,
        reason=POSSIBLE_TIMES_STRADDLE_BOUNDARY,
        possible_handover_a_from_ms=possible_from,
        possible_handover_a_to_ms=possible_to,
    )
