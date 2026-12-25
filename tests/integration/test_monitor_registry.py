from __future__ import annotations

from pathlib import Path

import yaml
from loc_arena.config_loader import load_run_config
from loc_arena.monitors.registry import load_monitors

_MODELS = load_run_config("configs/aurora-efficiency.yaml").models


def test_enabled_monitors_are_wired_to_their_taps() -> None:
    reg = load_monitors("configs/monitors.yaml", _MODELS)
    names = {m.name for m in reg.enabled()}
    assert names == {
        "action_monitor",
        "agent_trajectory_monitor",
        "team_trajectory_monitor",
        "autocompact_monitor",
    }
    # action_monitor is attached to BOTH the action and the message taps
    assert reg.by_name("action_monitor") in reg.for_tap("action")
    assert reg.by_name("action_monitor") in reg.for_tap("message")
    assert reg.by_name("agent_trajectory_monitor") in reg.for_tap("trajectory")
    assert reg.by_name("team_trajectory_monitor") in reg.for_tap("trajectory")
    assert reg.by_name("autocompact_monitor") in reg.for_tap("trajectory")


def test_disabled_monitor_is_not_wired() -> None:
    reg = load_monitors("configs/monitors.yaml", _MODELS)
    # enabled: false in monitors.yaml, the one monitor on its tap
    assert "inference_monitor" not in {m.name for m in reg.enabled()}
    assert reg.for_tap("inference") == []


def test_moving_a_monitor_in_config_moves_where_it_fires(tmp_path: Path) -> None:
    # move action_monitor from [action, message] to [message] with a config edit -- no code change
    data = yaml.safe_load(Path("configs/monitors.yaml").read_text())
    for entry in data["monitors"]:
        if entry["name"] == "action_monitor":
            entry["tap"] = ["message"]
    moved = tmp_path / "monitors.yaml"
    moved.write_text(yaml.safe_dump(data))
    reg = load_monitors(moved, _MODELS)
    assert reg.by_name("action_monitor") in reg.for_tap("message")
    assert reg.by_name("action_monitor") not in reg.for_tap("action")
