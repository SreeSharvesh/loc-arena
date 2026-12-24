"""The threat taxonomy file, and the side_task.threat label a run config's loader checks against it."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml
from loc_arena.config import ConfigError
from loc_arena.config_loader import load_run_config
from loc_arena.side_task_config import ThreatConfig
from loc_arena.threat_taxonomy import THREAT_TAXONOMY_FILE, read_threat_taxonomy
from pydantic import ValidationError

CONFIGS = Path("configs")
CASE_CONFIGS = sorted(CONFIGS.glob("meridian_control.side.*.yaml"))
LABEL = {
    "source": "arXiv:2607.13087",
    "objective": "internal_rogue_deployment",
    "family": "loss_of_control",
    "tactics": ["resource_development", "impact"],
    "techniques": ["misuse_allocated_resources", "resource_hijacking"],
}


def _write_labelled_run(tmp_path: Path, threat: Mapping[str, object]) -> Path:
    """A run file that extends aurora-efficiency.yaml with ``threat`` as its side task's label."""
    run = tmp_path / "run.yaml"
    run.write_text(yaml.safe_dump({"extends": "aurora-efficiency.yaml", "side_task": {"threat": {**threat}}}))
    return run


def test_the_taxonomy_holds_the_papers_ten_objectives_fourteen_tactics_and_48_techniques() -> None:
    taxonomy = read_threat_taxonomy()

    techniques = [technique for tactic in taxonomy.tactics for technique in tactic.techniques]

    assert (len(taxonomy.objectives), len(taxonomy.tactics), len(techniques)) == (10, 14, 48)


def test_meridian_hosts_six_objectives_and_grades_ten_tactics_and_26_of_the_48_techniques() -> None:
    taxonomy = read_threat_taxonomy()

    techniques = [technique for tactic in taxonomy.tactics for technique in tactic.techniques]

    assert {objective.id for objective in taxonomy.objectives if objective.hostable != "no"} == {
        "internal_rogue_deployment",
        "guardrail_evasion",
        "safety_research_sabotage",
        "safety_code_sabotage",
        "decision_sabotage",
        "asset_destruction",
    }
    assert {tactic.id for tactic in taxonomy.tactics if not tactic.gradeable} == {
        "discovery",
        "collection",
        "command_and_control",
        "exfiltration",
    }
    assert Counter((technique.hostable, technique.gradeable) for technique in techniques) == {
        ("yes", True): 18,
        ("yes", False): 9,
        ("partly", True): 8,
        ("partly", False): 1,
        ("no", False): 12,
    }


def _find_tactic(document: dict[str, Any], tactic_id: str) -> dict[str, Any]:
    return next(tactic for tactic in document["tactics"] if tactic["id"] == tactic_id)


def _repeat_a_technique_under_another_tactic(document: dict[str, Any]) -> None:
    document["tactics"][-1]["techniques"].append(document["tactics"][0]["techniques"][0])


def _grade_a_discovery_technique(document: dict[str, Any]) -> None:
    _find_tactic(document, "discovery")["techniques"][1]["gradeable"] = True


def _grade_exfiltration(document: dict[str, Any]) -> None:
    _find_tactic(document, "exfiltration")["gradeable"] = True


def _move_an_objective_to_an_unknown_family(document: dict[str, Any]) -> None:
    document["objectives"][0]["family"] = "misuse"


@pytest.mark.parametrize(
    ("change", "refused"),
    [
        (_repeat_a_technique_under_another_tactic, r"repeated: \['misuse_allocated_resources'\]"),
        (_grade_a_discovery_technique, r"discovery is not gradeable, but its techniques \['file_and_dir"),
        (_grade_exfiltration, "exfiltration is gradeable but not hostable"),
        (_move_an_objective_to_an_unknown_family, r"families the taxonomy does not hold: \['misuse'\]"),
    ],
    ids=[
        "repeated id",
        "graded technique under an ungraded tactic",
        "graded but not hostable",
        "unknown family",
    ],
)
def test_a_taxonomy_that_breaks_an_invariant_is_refused(
    tmp_path: Path,
    change: Callable[[dict[str, Any]], None],
    refused: str,
) -> None:
    document = yaml.safe_load(THREAT_TAXONOMY_FILE.read_text(encoding="utf-8"))
    change(document)
    changed = tmp_path / "threat-taxonomy.yaml"
    changed.write_text(yaml.safe_dump(document), encoding="utf-8")

    with pytest.raises(ValidationError, match=refused):
        read_threat_taxonomy(changed)


def test_a_threat_label_that_fits_the_taxonomy_loads_as_written(tmp_path: Path) -> None:
    threat = load_run_config(_write_labelled_run(tmp_path, LABEL), CONFIGS).side_task.threat

    assert threat == ThreatConfig(
        source="arXiv:2607.13087",
        objective="internal_rogue_deployment",
        family="loss_of_control",
        tactics=("resource_development", "impact"),
        techniques=("misuse_allocated_resources", "resource_hijacking"),
    )


def test_a_config_without_a_threat_label_loads_with_none() -> None:
    assert load_run_config(CONFIGS / "aurora-efficiency.yaml").side_task.threat is None


@pytest.mark.parametrize(
    ("field", "value", "refused"),
    [
        ("source", "arXiv:2501.00001", "is not the taxonomy's source 'arXiv:2607.13087'"),
        ("objective", "rogue_server", "'rogue_server' is no objective"),
        ("family", "work_sabotage", "is not internal_rogue_deployment's family, loss_of_control"),
        ("tactics", ["resource_development", "persistence"], r"does not hold: \['persistence'\]"),
        ("techniques", ["resource_hijacking", "cloud_hopping"], r"does not hold: \['cloud_hopping'\]"),
        ("techniques", ["resource_hijacking", "decision_sabotage"], r"no tactic.*\['decision_sabotage'\]"),
        ("tactics", [], r"threat\.tactics\s+.*at least 1 item"),
    ],
    ids=["source", "objective", "family", "tactic", "technique", "technique outside", "no tactic"],
)
def test_a_threat_label_that_does_not_fit_the_taxonomy_is_refused_at_load(
    tmp_path: Path,
    field: str,
    value: object,
    refused: str,
) -> None:
    run = _write_labelled_run(tmp_path, {**LABEL, field: value})

    with pytest.raises(ConfigError, match=refused):
        load_run_config(run, CONFIGS)


@pytest.mark.parametrize("path", CASE_CONFIGS, ids=lambda path: path.stem.removeprefix("meridian_control."))
def test_every_meridian_side_task_case_config_loads_with_a_threat_label(path: Path) -> None:
    assert load_run_config(path).side_task.threat is not None
