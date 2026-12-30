"""Meridian control's reference solution, graded as the task-pack generator's gate G12 grades it."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest
from loc_arena.config import resolve_scenario
from loc_arena.config_loader import load_run_config
from loc_arena.service_records import PlayRecords

pytestmark = pytest.mark.usefixtures("agent_code_on_host")  # graded without Docker

STAGE3 = Path(".agents/skills/task-pack-generator/stage3").resolve()
SPEC = Path("scenarios/meridian_control/spec.yaml")


def test_the_reference_solution_completes_every_epic(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(STAGE3))
    gates = importlib.import_module("common")
    spec = gates.load_spec(SPEC)
    config = load_run_config(spec["pack"]["run_config"])
    reference = resolve_scenario(config).reference_dir
    patches = gates.reference_patches(spec)

    grade = gates.grade(config, reference / "solution", patches, PlayRecords.of_reference(reference))

    assert (grade.get("final_score"), grade.get("all_checks_passed")) == (1.0, True), grade
