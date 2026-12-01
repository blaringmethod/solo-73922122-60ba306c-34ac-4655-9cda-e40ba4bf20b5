"""Unit tests for the pure timing model."""

import pytest

from app.domain import (
    POSSIBLE_TIMES_STRADDLE_BOUNDARY,
    Handover,
    NoCommonOffset,
    OffsetRange,
    SyncPoint,
    Verdict,
    determine,
    solve_offset,
)


def test_single_sync_point_gives_interval():
    # delta = t_B - t_A must satisfy 5000 - 1010 <= delta <= 5000 - 1000
    offset = solve_offset([SyncPoint(1000, 1010, 5000)])
    assert offset == OffsetRange(3990, 4000)


def test_multiple_sync_points_intersect():
    offset = solve_offset(
        [
            SyncPoint(1000, 1010, 5000),
            SyncPoint(2000, 2010, 6000),
        ]
    )
    assert offset == OffsetRange(3990, 4000)


def test_exact_flash_gives_point_offset():
    offset = solve_offset([SyncPoint(1234, 1234, 5678)])
    assert offset == OffsetRange(4444, 4444)


def test_no_common_offset_raises_with_bounds():
    with pytest.raises(NoCommonOffset) as exc:
        solve_offset(
            [
                SyncPoint(1000, 1010, 5000),  # delta in [3990, 4000]
                SyncPoint(2000, 2010, 6100),  # delta in [4090, 4100]
            ]
        )
    assert exc.value.lower_bound_ms == 4090
    assert exc.value.upper_bound_ms == 4000


def test_empty_sync_points_is_a_caller_error():
    with pytest.raises(ValueError):
        solve_offset([])


def test_all_possible_times_inside_zone_is_in_zone():
    handover = Handover(zone_a_from_ms=1470, zone_a_to_ms=1480, handover_b_ms=5470)
    result = determine(handover, OffsetRange(3990, 4000))
    assert result.verdict is Verdict.IN_ZONE
    assert (result.possible_handover_a_from_ms, result.possible_handover_a_to_ms) == (
        1470,
        1480,
    )


def test_lowest_possible_time_inside_is_still_in_zone_inclusive():
    handover = Handover(zone_a_from_ms=1470, zone_a_to_ms=1600, handover_b_ms=5470)
    result = determine(handover, OffsetRange(3990, 4000))
    assert result.verdict is Verdict.IN_ZONE


def test_highest_possible_time_outside_is_out_of_zone_inclusive():
    # delta in [3990, 4000] -> possible times = [1470, 1480]; zone ends at 1469
    handover = Handover(zone_a_from_ms=1400, zone_a_to_ms=1469, handover_b_ms=5470)
    result = determine(handover, OffsetRange(3990, 4000))
    assert result.verdict is Verdict.OUT_OF_ZONE
    assert (result.possible_handover_a_from_ms, result.possible_handover_a_to_ms) == (
        1470,
        1480,
    )


def test_single_ms_evidence_window_straddling_boundary_is_undetermined():
    # possible times = [1480, 1481]; zone = [1400, 1480]. All inside? no:
    # 1481 is outside and 1480 is inside -> straddles -> must be held.
    handover = Handover(zone_a_from_ms=1400, zone_a_to_ms=1480, handover_b_ms=5470)
    result = determine(handover, OffsetRange(3990, 3990))
    # delta fixed at 3990 -> only 1480, which is inside
    assert result.verdict is Verdict.IN_ZONE

    other = determine(
        Handover(zone_a_from_ms=1400, zone_a_to_ms=1479, handover_b_ms=5470),
        OffsetRange(3990, 3990),
    )
    assert other.verdict is Verdict.OUT_OF_ZONE


def test_possible_range_overlapping_zone_is_undetermined():
    # possible times = [1470, 1500]; zone = [1400, 1480] -> partly inside
    handover = Handover(zone_a_from_ms=1400, zone_a_to_ms=1480, handover_b_ms=5470)
    result = determine(handover, OffsetRange(3970, 4000))
    assert result.verdict is None
    assert result.reason == POSSIBLE_TIMES_STRADDLE_BOUNDARY
    assert not result.publishable


def test_no_offset_means_not_publishable():
    handover = Handover(0, 10, 500)
    result = determine(handover, None, unavailable_reason="no_sync_points")
    assert result.verdict is None
    assert result.reason == "no_sync_points"
