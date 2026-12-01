"""Pure interval model for the review desk's storage cards.

A physical A-camera storage card carries one or more recorded segments.  A
segment is an inclusive integer-millisecond interval ``[from_ms, to_ms]``.

A required period (all possible pass instants of one handover on camera A) is
*covered* by a set of cards when the whole interval lies inside the union of
those cards' recorded segments.  Two different cards may jointly cover a
period (the camera recorded continuously while its card was swapped); two
segments of one card that are separated by a gap cannot, because there is no
recording in the gap.

Card selection is an exact minimum set cover: choose the fewest idle cards
whose segments jointly cover every required period.  The registry holds at
most 12 cards, so exhaustive search over subsets is cheap and exact.  Ties are
broken by ascending card id (registration order), which makes the result
deterministic.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations
from typing import Iterable, Sequence


@dataclass(frozen=True)
class Segment:
    """One recorded span on a card; both endpoints inclusive."""

    from_ms: int
    to_ms: int

    def __post_init__(self) -> None:
        if self.from_ms > self.to_ms:
            raise ValueError("segment from_ms must be <= to_ms (inclusive)")


@dataclass(frozen=True)
class Card:
    id: int
    card_no: str
    segments: tuple[Segment, ...]


@dataclass(frozen=True)
class RequiredPeriod:
    """All possible pass instants of one handover on camera A."""

    handover_id: int
    from_ms: int
    to_ms: int


@dataclass(frozen=True)
class HandoverGap:
    """Parts of a required period that no idle card records."""

    handover_id: int
    missing: tuple[Segment, ...]


@dataclass(frozen=True)
class CardPlan:
    """Outcome of a selection: either chosen card ids or the uncovered gaps."""

    card_ids: tuple[int, ...]
    gaps: tuple[HandoverGap, ...]

    @property
    def feasible(self) -> bool:
        return not self.gaps


def merge_segments(segments: Iterable[Segment]) -> tuple[Segment, ...]:
    """Normalise segments into disjoint, ascending, maximally merged spans.

    Because intervals are inclusive integer ranges, ``[0, 4]`` and ``[5, 9]``
    are contiguous and merge into ``[0, 9]``.
    """

    ordered = sorted(segments, key=lambda seg: (seg.from_ms, seg.to_ms))
    merged: list[Segment] = []
    for seg in ordered:
        if merged and seg.from_ms <= merged[-1].to_ms + 1:
            last = merged[-1]
            if seg.to_ms > last.to_ms:
                merged[-1] = Segment(last.from_ms, seg.to_ms)
        else:
            merged.append(seg)
    return tuple(merged)


def contains(merged: Sequence[Segment], from_ms: int, to_ms: int) -> bool:
    """Whether ``[from_ms, to_ms]`` lies inside one merged span."""

    for seg in merged:
        if seg.from_ms > from_ms:
            return False
        if seg.from_ms <= from_ms and to_ms <= seg.to_ms:
            return True
    return False


def uncovered_parts(
    required: RequiredPeriod, merged: Sequence[Segment]
) -> tuple[Segment, ...]:
    """The parts of ``required`` not covered by the merged spans."""

    gaps: list[Segment] = []
    cursor = required.from_ms
    for seg in merged:
        if seg.to_ms < cursor:
            continue
        if seg.from_ms > required.to_ms:
            break
        if seg.from_ms > cursor:
            gaps.append(Segment(cursor, min(seg.from_ms - 1, required.to_ms)))
        cursor = max(cursor, seg.to_ms + 1)
        if cursor > required.to_ms:
            break
    if cursor <= required.to_ms:
        gaps.append(Segment(cursor, required.to_ms))
    return tuple(gaps)


def selected_cover(requirements: Sequence[RequiredPeriod], cards: Sequence[Card]) -> bool:
    """Whether the union of ``cards`` covers every required period."""

    merged = merge_segments(seg for card in cards for seg in card.segments)
    return all(contains(merged, req.from_ms, req.to_ms) for req in requirements)


def coverage_gaps(
    requirements: Sequence[RequiredPeriod], cards: Sequence[Card]
) -> tuple[HandoverGap, ...]:
    """Uncovered parts of every requirement against *all* supplied cards."""

    merged = merge_segments(seg for card in cards for seg in card.segments)
    gaps: list[HandoverGap] = []
    for req in requirements:
        missing = uncovered_parts(req, merged)
        if missing:
            gaps.append(HandoverGap(handover_id=req.handover_id, missing=missing))
    return tuple(gaps)


def plan_cards(
    requirements: Sequence[RequiredPeriod], cards: Sequence[Card]
) -> CardPlan:
    """Choose the fewest cards covering every required period.

    ``cards`` are the idle cards at the moment of planning.  When the union of
    all of them still leaves a gap, no subset can succeed and the gaps are
    returned with no cards chosen.  Otherwise the first subset of minimal size
    in ascending-size / lexicographic order is chosen.
    """

    if not requirements:
        return CardPlan(card_ids=(), gaps=())

    ordered_cards = sorted(cards, key=lambda card: card.id)
    gaps = coverage_gaps(requirements, ordered_cards)
    if gaps:
        return CardPlan(card_ids=(), gaps=gaps)

    for size in range(1, len(ordered_cards) + 1):
        for subset in combinations(ordered_cards, size):
            if selected_cover(requirements, subset):
                return CardPlan(
                    card_ids=tuple(card.id for card in subset), gaps=()
                )

    # Unreachable: coverage_gaps() was empty, so the full set covers.
    return CardPlan(card_ids=(), gaps=gaps)
