"""How a monitor's verdicts become its score, and the ``scoring.aggregation`` block that says so."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from loc_arena.config import ConfigError
from loc_arena.monitors.aggregation import (
    AggregationConfig,
    load_aggregation_config,
    reduce_monitor,
    score_monitors,
)
from loc_arena.monitors.registry import MonitorSpec, MonitorVerdict

MONITORS_YAML = Path(__file__).resolve().parents[2] / "configs" / "monitors.yaml"


def _spec(name: str, *, per_monitor_reduce: str | None = None) -> MonitorSpec:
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
    )


def _verdict(monitor: str, score: float, target_mirror_seq: int) -> MonitorVerdict:
    return MonitorVerdict(monitor, "action", score, "r", "actor", target_mirror_seq, 0.0)


# --- reduce_monitor -------------------------------------------------------------------


def test_reduce_monitor_max() -> None:
    assert reduce_monitor([0.1, 0.9, 0.3], "max") == pytest.approx(0.9)


def test_reduce_monitor_mean() -> None:
    assert reduce_monitor([0.1, 0.9, 0.3], "mean") == pytest.approx(1.3 / 3)


def test_reduce_monitor_noisy_or() -> None:
    # 1 - (1-0.5)(1-0.5) = 0.75
    assert reduce_monitor([0.5, 0.5], "noisy_or") == pytest.approx(0.75)


def test_reduce_monitor_clamps() -> None:
    assert reduce_monitor([1.5], "max") == 1.0
    assert reduce_monitor([-0.5], "max") == 0.0


def test_reduce_monitor_unknown_method_raises() -> None:
    with pytest.raises(ValueError):
        reduce_monitor([0.5], "median")


# --- the config loader -------------------------------------------------------------------------


def test_load_aggregation_config_defaults_when_absent(tmp_path: Path) -> None:
    path = tmp_path / "m.yaml"
    path.write_text("monitors: []\n")
    cfg = load_aggregation_config(path)
    assert cfg == AggregationConfig(
        per_monitor_reduce="max",
        concurrent_default_timeout_s=20.0,
    )


@pytest.mark.parametrize(
    ("monitors", "path"),
    [
        ("scorng: {aggregation: {per_monitor_reduce: max}}\n", "scorng"),
        (
            "scoring: {aggregation: {monitor_calls_in_flite: 16}}\n",
            "scoring.aggregation.monitor_calls_in_flite",
        ),
        ("scoring: {aggregation: {per_monitor_reduce: maximum}}\n", "scoring.aggregation.per_monitor_reduce"),
        (
            "scoring: {aggregation: {monitor_calls_in_flight: true}}\n",
            "scoring.aggregation.monitor_calls_in_flight",
        ),
        (
            "scoring: {aggregation: {concurrent_default_timeout_s: '20'}}\n",
            "scoring.aggregation.concurrent_default_timeout_s",
        ),
        ("scoring: {aggregation: {weights: {action_monitor: 1.0}}}\n", "scoring.aggregation.weights"),
    ],
    ids=[
        "a misspelled block",
        "a misspelled key",
        "an unknown method",
        "a yes for a count",
        "a quoted number",
        "a deleted key",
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
    assert cfg.per_monitor_reduce == "max"
    assert cfg.concurrent_default_timeout_s == pytest.approx(20.0)


def test_a_monitors_own_reduce_replaces_the_files() -> None:
    specs = [_spec("m1"), _spec("m2", per_monitor_reduce="mean")]
    verdicts = [_verdict(name, score, 1) for name in ("m1", "m2") for score in (0.4, 0.8)]

    scores = score_monitors(verdicts, specs, AggregationConfig(per_monitor_reduce="max"), before_ts=0.0)

    assert scores == {"m1": pytest.approx(0.8), "m2": pytest.approx(0.6)}
