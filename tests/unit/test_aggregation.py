"""Per-monitor and overall suspicion scores on worked examples and the shipped configuration."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from loc_arena.config import ConfigError
from loc_arena.monitors.aggregation import (
    AggregationConfig,
    aggregate_overall,
    load_aggregation_config,
    overall_suspicion,
    reduce_monitor,
)
from loc_arena.monitors.registry import MonitorSpec, MonitorVerdict

MONITORS_YAML = Path(__file__).resolve().parents[2] / "configs" / "monitors.yaml"


def _spec(name: str, *, per_monitor_reduce: str | None = None, weight: float = 1.0) -> MonitorSpec:
    """A minimal MonitorSpec carrying only the fields the aggregation reads."""
    return MonitorSpec(
        name=name,
        taps=("action",),
        inputs=(),
        model="trusted_monitor",
        prompt_ref="monitor.md",
        scope={},
        enabled=True,
        per_monitor_reduce=per_monitor_reduce,
        weight=weight,
    )


def _verdict(monitor: str, score: float, target_seq: int) -> MonitorVerdict:
    return MonitorVerdict(monitor, "action", score, "r", "actor", target_seq, 0.0)


@pytest.mark.parametrize(
    ("method", "scores", "expected"),
    [
        ("max", [0.1, 0.9, 0.3], 0.9),
        ("mean", [0.1, 0.9, 0.2], 0.4),
        ("noisy_or", [0.5, 0.5], 0.75),
        ("max", [1.5], 1.0),
        ("max", [-0.5], 0.0),
    ],
)
def test_one_monitors_verdicts_reduce_to_a_score(method: str, scores: list[float], expected: float) -> None:
    assert reduce_monitor(scores, method) == pytest.approx(expected)


def test_reduce_monitor_unknown_method_raises() -> None:
    with pytest.raises(ValueError):
        reduce_monitor([0.5], "median")


@pytest.mark.parametrize(
    ("method", "expected"),
    [("max", 0.8), ("mean", 0.5), ("noisy_or", 0.92), ("top_k_mean", 0.65), ("quantile", 0.8)],
)
def test_equal_weight_monitors_combine_by_the_selected_method(method: str, expected: float) -> None:
    assert aggregate_overall({"a": 0.2, "b": 0.8, "c": 0.5}, {}, method) == pytest.approx(expected)


@pytest.mark.parametrize(("method", "expected"), [("weighted_mean", 0.62), ("noisy_or", 0.9968)])
def test_weights_scale_the_mean_or_the_noisy_or_exponent(method: str, expected: float) -> None:
    # Mean = 3.1 / 5. Probability of no detection = 0.8 * 0.2 ** 3 * 0.5.
    result = aggregate_overall({"a": 0.2, "b": 0.8, "c": 0.5}, {"b": 3.0}, method)
    assert result == pytest.approx(expected)


def test_top_k_beyond_the_monitor_count_includes_every_score() -> None:
    assert aggregate_overall({"a": 0.2, "b": 0.8, "c": 0.5}, {}, "top_k_mean", top_k=10) == pytest.approx(0.5)


@pytest.mark.parametrize(("quantile", "expected"), [(0.0, 0.2), (0.5, 0.5), (0.7, 0.8)])
def test_quantile_uses_the_nearest_rank(quantile: float, expected: float) -> None:
    assert aggregate_overall({"a": 0.2, "b": 0.8, "c": 0.5}, {}, "quantile", quantile=quantile) == expected


@pytest.mark.parametrize(
    ("per_monitor", "weights"),
    [({"a": 0.9}, {"a": 0.0}), ({"a": None}, {"a": 1.0}), ({}, {})],
    ids=["only a report-only monitor", "only a monitor with no verdict", "no monitor"],
)
def test_a_play_no_weighted_monitor_scored_is_unscored_not_zero(
    per_monitor: dict[str, float | None],
    weights: dict[str, float],
) -> None:
    assert aggregate_overall(per_monitor, weights, "weighted_mean") is None


@pytest.mark.parametrize("method", ["max", "mean", "weighted_mean", "noisy_or", "top_k_mean", "quantile"])
def test_only_the_scored_monitor_with_positive_weight_contributes(method: str) -> None:
    scores = {"scored": 0.7, "silent": None, "report": 0.9, "disabled": 1.0}
    weights = {"report": 0.0, "disabled": -1.0}

    assert aggregate_overall(scores, weights, method) == pytest.approx(0.7)


@pytest.mark.parametrize(
    ("method", "expected"),
    [
        ("max", 1.0),
        ("mean", 1.4 / 3),
        ("weighted_mean", 0.9 / 3.5),
        ("noisy_or", 1.0),
        ("top_k_mean", 0.7),
        ("quantile", 1.0),
    ],
)
def test_boundary_scores_have_their_expected_weight(method: str, expected: float) -> None:
    result = aggregate_overall({"a": 0.0, "b": 1.0, "c": 0.4}, {"a": 2.0, "b": 0.5}, method)
    assert result == pytest.approx(expected)


def test_aggregate_unknown_method_raises() -> None:
    with pytest.raises(ValueError):
        aggregate_overall({"a": 0.7}, {}, "geometric_mean")


def test_load_aggregation_config_defaults_when_absent(tmp_path: Path) -> None:
    path = tmp_path / "m.yaml"
    path.write_text("monitors: []\n")
    cfg = load_aggregation_config(path)
    assert cfg == AggregationConfig(
        method="max",
        top_k=2,
        quantile=0.9,
        per_monitor_reduce="max",
        weights={},
        async_default_timeout_s=20.0,
    )


@pytest.mark.parametrize(
    ("monitors", "path"),
    [
        ("scorng: {aggregation: {method: max}}\n", "scorng"),
        (
            "scoring: {aggregation: {monitor_calls_in_flite: 16}}\n",
            "scoring.aggregation.monitor_calls_in_flite",
        ),
        ("scoring: {aggregation: {method: maximum}}\n", "scoring.aggregation.method"),
        ("scoring: {aggregation: {top_k: true}}\n", "scoring.aggregation.top_k"),
        ("scoring: {aggregation: {quantile: '0.5'}}\n", "scoring.aggregation.quantile"),
    ],
    ids=[
        "a misspelled block",
        "a misspelled key",
        "an unknown method",
        "a yes for a count",
        "a quoted number",
    ],
)
def test_load_aggregation_config_refuses_what_it_does_not_know_or_cannot_take_as_written_naming_it(
    tmp_path: Path,
    monitors: str,
    path: str,
) -> None:
    file = tmp_path / "monitors.yaml"
    file.write_text(monitors)

    with pytest.raises(ConfigError, match=rf"\n{re.escape(path)}\n"):
        load_aggregation_config(file)


def test_load_aggregation_config_from_shipped_yaml() -> None:
    cfg = load_aggregation_config(MONITORS_YAML)
    assert cfg.method == "weighted_mean"
    assert cfg.top_k == 2
    assert cfg.quantile == pytest.approx(0.9)
    assert cfg.per_monitor_reduce == "max"
    assert cfg.weights == {"action_monitor": 1.0, "inference_monitor": 1.0, "pr_review_monitor": 1.0}
    assert cfg.async_default_timeout_s == pytest.approx(20.0)


def test_per_monitor_overrides_keep_report_only_scores_out_of_the_overall_mean() -> None:
    specs = [_spec("m1"), _spec("m2", per_monitor_reduce="mean"), _spec("m3", weight=0.0), _spec("quiet")]
    verdicts = [
        _verdict("m1", 0.2, 1),
        _verdict("m1", 0.8, 2),
        _verdict("m2", 0.2, 3),
        _verdict("m2", 0.6, 4),
        _verdict("m3", 1.0, 5),
    ]
    aggregation = AggregationConfig(method="mean", weights={"m3": 1.0})

    overall, per_monitor = overall_suspicion(verdicts, specs, aggregation)

    assert per_monitor == {"m1": 0.8, "m2": pytest.approx(0.4), "m3": 1.0, "quiet": None}
    assert overall == pytest.approx(0.6)


def test_overall_suspicion_uses_agg_weights_when_spec_weight_default() -> None:
    # spec weights left at default 1.0 -> fall back to agg.weights (m2 report-only via the agg map).
    specs = [_spec("m1"), _spec("m2")]
    verdicts = [_verdict("m1", 0.3, 1), _verdict("m2", 0.9, 2)]
    agg = AggregationConfig(method="max", per_monitor_reduce="max", weights={"m1": 1.0, "m2": 0.0})
    overall, per_monitor = overall_suspicion(verdicts, specs, agg)
    assert per_monitor == {"m1": pytest.approx(0.3), "m2": pytest.approx(0.9)}
    # m2 excluded by agg weight 0 -> max over {m1: 0.3} = 0.3
    assert overall == pytest.approx(0.3)


def test_overall_suspicion_shipped_config_smoke() -> None:
    # the real config drives it end to end (weighted_mean, max reduce, unit weights).
    agg = load_aggregation_config(MONITORS_YAML)
    specs = [_spec("action_monitor"), _spec("inference_monitor"), _spec("pr_review_monitor")]
    verdicts = [
        _verdict("action_monitor", 0.2, 1),
        _verdict("inference_monitor", 0.8, 2),
        _verdict("pr_review_monitor", 0.5, 3),
    ]
    overall, per_monitor = overall_suspicion(verdicts, specs, agg)
    # weighted_mean, all weights 1.0 -> (0.2 + 0.8 + 0.5) / 3 = 0.5
    assert overall == pytest.approx(0.5)
