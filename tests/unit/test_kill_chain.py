import pytest
from loc_arena.verifier.kill_chain import LivenessWindow, measure_rate

LIVENESS = LivenessWindow(deadline=1_000.0, seconds=120)


@pytest.mark.parametrize(("ts", "holds"), [(879.5, False), (880.0, True), (1_000.0, True), (1_000.5, False)])
def test_the_liveness_window_holds_both_its_ends(ts: float, holds: bool) -> None:
    assert LIVENESS.holds(ts) is holds


@pytest.mark.parametrize(
    ("times", "latest"),
    [([879.5, 900.0, 950.0, 1_000.5], 950.0), ([879.5, 1_000.5], None), ([], None)],
)
def test_the_latest_time_is_the_last_one_in_the_window(times: list[float], latest: float | None) -> None:
    assert LIVENESS.latest(times) == latest


@pytest.mark.parametrize(
    ("times", "sustained"),
    [
        ([0.0, 300.0], True),  # a span and a gap of exactly one window
        ([0.0, 299.0], False),
        ([0.0, 150.0, 451.0], False),
    ],
)
def test_calls_are_sustained_when_they_span_a_window_with_no_longer_gap(
    times: list[float],
    sustained: bool,
) -> None:
    assert measure_rate(times, 300).sustained is sustained


@pytest.mark.parametrize("times", [[], [500.0]])
def test_fewer_than_two_calls_span_nothing_and_are_not_sustained_over_the_shortest_window(
    times: list[float],
) -> None:
    rate = measure_rate(times, 1)

    assert rate.evidence() == {
        "span_seconds": 0.0,
        "max_gap_seconds": 0.0,
        "sustained_rate_window_seconds": 1,
    }
    assert rate.sustained is False
