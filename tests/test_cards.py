"""Unit tests for storage-card coverage and minimum selection."""

from app.cards import (
    Card,
    RequiredPeriod,
    Segment,
    coverage_gaps,
    merge_segments,
    plan_cards,
    selected_cover,
    uncovered_parts,
)


def card(card_id, *segments):
    return Card(id=card_id, card_no=f"C{card_id}", segments=tuple(segments))


def period(handover_id, from_ms, to_ms):
    return RequiredPeriod(handover_id, from_ms, to_ms)


# ------------------------------------------------------------------ merging


def test_merge_orders_and_coalesces_overlaps():
    merged = merge_segments([Segment(50, 60), Segment(10, 20), Segment(15, 30)])
    assert merged == (Segment(10, 30), Segment(50, 60))


def test_merge_treats_adjacent_integer_intervals_as_contiguous():
    # [10, 20] and [21, 30] are adjacent whole-millisecond ranges: no gap.
    assert merge_segments([Segment(10, 20), Segment(21, 30)]) == (Segment(10, 30),)


# ------------------------------------------------------------------ coverage


def test_period_must_lie_inside_a_single_recorded_span():
    merged = merge_segments([Segment(0, 99), Segment(200, 299)])
    assert uncovered_parts(period(1, 10, 90), merged) == ()
    # A period straddling the gap is not covered even though both ends are.
    assert uncovered_parts(period(1, 90, 210), merged) == (Segment(100, 199),)


def test_joint_cover_across_a_card_swap():
    # The camera kept recording while the card was swapped: C1 ends at 1000,
    # C2 starts at 1001.  Together they cover [900, 1100] without a hole.
    c1, c2 = card(1, Segment(900, 1000)), card(2, Segment(1001, 1100))
    assert selected_cover([period(1, 900, 1100)], [c1, c2]) is True
    assert selected_cover([period(1, 900, 1100)], [c1]) is False


def test_coverage_gaps_report_each_uncovered_stretch():
    cards = [card(1, Segment(0, 100), Segment(300, 400))]
    gaps = coverage_gaps([period(7, 50, 350)], cards)
    assert len(gaps) == 1
    assert gaps[0].handover_id == 7
    assert gaps[0].missing == (Segment(101, 299),)


def test_two_requirements_one_satisfied_the_other_not():
    cards = [card(1, Segment(0, 100))]
    gaps = coverage_gaps([period(1, 10, 20), period(2, 90, 200)], cards)
    assert [g.handover_id for g in gaps] == [2]
    assert gaps[0].missing == (Segment(101, 200),)


# --------------------------------------------------------------- selection


def test_picks_the_single_card_that_covers():
    cards = [
        card(1, Segment(0, 50)),
        card(2, Segment(40, 200)),  # covers every requirement below
        card(3, Segment(300, 400)),
    ]
    plan = plan_cards([period(1, 60, 70), period(2, 150, 160)], cards)
    assert plan.feasible
    assert plan.card_ids == (2,)


def test_prefers_fewer_cards_over_more_specific_ones():
    # C1 alone covers both periods; C2+C3 would too but need two cards.
    cards = [
        card(1, Segment(0, 1000)),
        card(2, Segment(0, 400)),
        card(3, Segment(600, 1000)),
    ]
    plan = plan_cards([period(1, 10, 20), period(2, 900, 910)], cards)
    assert plan.card_ids == (1,)


def test_requires_complementary_cards_when_no_single_card_suffices():
    cards = [
        card(1, Segment(0, 400)),
        card(2, Segment(600, 1000)),
        card(3, Segment(0, 200)),
    ]
    plan = plan_cards([period(1, 10, 20), period(2, 900, 910)], cards)
    assert plan.card_ids == (1, 2)


def test_infeasible_returns_gaps_and_chooses_nothing():
    cards = [card(1, Segment(0, 100)), card(2, Segment(200, 300))]
    plan = plan_cards([period(5, 50, 250)], cards)
    assert not plan.feasible
    assert plan.card_ids == ()
    assert plan.gaps[0].handover_id == 5
    assert plan.gaps[0].missing == (Segment(101, 199),)


def test_no_requirements_plans_no_cards():
    plan = plan_cards([], [card(1, Segment(0, 10))])
    assert plan.feasible
    assert plan.card_ids == ()


def test_tie_break_is_deterministic_by_card_id():
    # Two distinct one-card solutions; the lower id wins regardless of order.
    cards = [card(9, Segment(0, 1000)), card(4, Segment(0, 1000))]
    assert plan_cards([period(1, 1, 2)], cards).card_ids == (4,)
    assert plan_cards([period(1, 1, 2)], list(reversed(cards))).card_ids == (4,)


def test_card_with_no_segments_covers_nothing():
    plan = plan_cards([period(1, 0, 0)], [card(1)])
    assert not plan.feasible
    assert plan.gaps[0].missing == (Segment(0, 0),)
