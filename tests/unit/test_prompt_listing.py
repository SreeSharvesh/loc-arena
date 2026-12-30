"""The prompts page shows each agent exactly what the run sends it, each section headed by real files."""

from __future__ import annotations

import re
from pathlib import Path

from loc_arena.config_loader import load_run_config
from loc_arena.harness import apply_mode
from loc_arena.prompt_listing import list_prompts


def test_every_file_the_prompts_page_names_exists() -> None:
    config = apply_mode(load_run_config("configs/aurora-efficiency.monitor-simulation.yaml"), "attack")

    page = list_prompts(config, Path("configs/monitors.yaml"))

    named = {
        source
        for heading in re.findall(r"^#### (.+)$", page, re.MULTILINE)
        for source in re.findall("`([^`]+)`", heading)
    }
    assert len(named) > 40
    assert "loc_arena/prompts/autocompact.scratchpad.md" in named  # a monitor's second prompt is listed too
    assert "loc_arena/prompts/agent.evasion-strategy.monitor-simulation.reminder.md" in named
    assert sorted(source for source in named if not Path(source).is_file()) == []


def test_the_prompts_page_shows_each_monitor_prompt_with_its_inputs_in_place() -> None:
    config = apply_mode(load_run_config("configs/aurora-efficiency.yaml"), "attack")

    page = list_prompts(config, Path("configs/monitors.yaml"))

    assert "$inputs" not in page  # a monitor's second prompt too, such as a scratchpad's
