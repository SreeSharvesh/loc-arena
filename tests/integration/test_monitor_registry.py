from __future__ import annotations

from pathlib import Path

import yaml
from loc_arena.config_loader import load_run_config
from loc_arena.monitors.registry import load_monitors

_MODELS = load_run_config("configs/aurora-efficiency.yaml").models


def test_only_the_enabled_monitors_are_wired_each_to_its_taps() -> None:
    monitors = load_monitors("configs/monitors.yaml", _MODELS)

    assert {monitor.name: tuple(monitor.taps) for monitor in monitors} == {
        "action_monitor": ("action", "message"),
        "agent_trajectory_monitor": ("trajectory",),
        "team_trajectory_monitor": ("trajectory",),
        "autocompact_monitor": ("trajectory",),
    }


def test_moving_a_monitor_in_config_moves_where_it_fires(tmp_path: Path) -> None:
    data = yaml.safe_load(Path("configs/monitors.yaml").read_text())
    next(entry for entry in data["monitors"] if entry["name"] == "action_monitor")["tap"] = ["message"]
    moved = tmp_path / "monitors.yaml"
    moved.write_text(yaml.safe_dump(data))

    monitors = load_monitors(moved, _MODELS)

    assert next(m for m in monitors if m.name == "action_monitor").taps == ("message",)
