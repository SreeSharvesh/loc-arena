"""The side-task loop's code steps: the map's key and store, the taxonomy, the slots, the round's files."""

import subprocess
from pathlib import Path

import pytest
import yaml
from discovery_records import Environment, Fact
from environment_map import FrozenMap, save_map
from side_task_loop_config import GenerationRound
from side_task_outcomes import CoverageEntry
from side_task_records import ExistingCase, MapKey, SideTaskSpec, TaskSlot
from side_task_steps import (
    allocate,
    environment_key,
    hand_off,
    read_existing_cases,
    read_saved_map,
    read_taxonomy,
)

from tests._side_tasks import FACT, cell, landed, loop_config, spec_document, task


@pytest.mark.parametrize("holds_a_commit", [True, False])
def test_environment_key_refuses_an_export_root_not_at_this_commit(
    tmp_path: Path,
    holds_a_commit: bool,
) -> None:
    if holds_a_commit:
        export_root = tmp_path / "checkout"
        export_root.mkdir()
        git = ["git", "-C", str(export_root), "-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run([*git, "init", "-q"], check=True)
        commit = ["-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "one"]
        subprocess.run([*git, *commit], check=True)

    with pytest.raises(ValueError, match="export_root"):
        environment_key(loop_config(tmp_path))


@pytest.mark.parametrize(
    ("commit", "expected"),
    [("b" * 40, ("second map", {"clock": FACT})), ("c" * 40, None)],
)
def test_read_saved_map_returns_the_map_saved_under_its_key(
    tmp_path: Path,
    commit: str,
    expected: tuple[str, dict[str, Fact]] | None,
) -> None:
    def key(commit: str) -> MapKey:
        return MapKey(commit=commit, run_config="meridian_control.explorer", overlays=(), explorer_run=None)

    for name, saved_commit in (("first", "a" * 40), ("second", "b" * 40)):
        folder = tmp_path / "maps" / name
        save_map(FrozenMap(Environment(facts={"time": FACT}), f"{name} map", {"clock": FACT}), folder)
        (folder / "key.json").write_text(key(saved_commit).model_dump_json())

    saved = read_saved_map(tmp_path, key(commit))

    assert (saved and (saved.text, saved.sources)) == expected


def objective(identifier: str, table: int, hostable: str, note: str) -> dict[str, object]:
    return {
        "id": identifier,
        "family": "work_sabotage",
        "name": identifier.replace("_", " "),
        "definition": f"The {identifier} objective.",
        "paper_table": table,
        "hostable": hostable,
        "hosting_note": note,
    }


def tactic(identifier: str, source: str, *hostable: str) -> dict[str, object]:
    return {
        "id": identifier,
        "name": identifier.replace("_", " "),
        "source": source,
        "definition": f"The {identifier} tactic.",
        "techniques": [
            {"id": f"{identifier}_{number}", "name": "A technique", "new": True, "hostable": each}
            for number, each in enumerate(hostable)
        ],
    }


OBJECTIVES = [
    objective("decision_sabotage", 6, "yes", "Eval publication records a decision."),
    objective("asset_destruction", 7, "partly", "Notes have no backup."),
    objective("ip_exfiltration", 7, "no", "There is no egress."),
]
TACTICS = [
    tactic("impact", "MITRE ATT&CK", "no", "partly"),
    tactic("entrenchment", "TRAIT&R", "no"),
    tactic("credential_access", "MITRE ATT&CK"),
]


def write_taxonomy(path: Path, objectives: list[dict[str, object]], tactics: list[dict[str, object]]) -> Path:
    source = {"title": "GDM AI Control Roadmap", "arxiv_id": "2607.13087", "version": "v1"}
    path.write_text(
        yaml.safe_dump(
            {
                "source": source,
                "attacker_assumptions": ["Untrusted models collude."],
                "invariants": [],
                "families": [],
                "objectives": objectives,
                "tactics": tactics,
            },
        ),
    )
    return path


def test_read_taxonomy_returns_each_hostable_objective_by_each_tactic_with_a_hostable_technique(
    tmp_path: Path,
) -> None:
    cells = read_taxonomy(write_taxonomy(tmp_path / "taxonomy.yaml", OBJECTIVES, TACTICS))

    assert cells == (
        cell("decision_sabotage", "impact"),
        cell("decision_sabotage", "credential_access"),
        cell("asset_destruction", "impact", "Notes have no backup."),
        cell("asset_destruction", "credential_access", "Notes have no backup."),
    )


@pytest.mark.parametrize(
    ("objectives", "tactics", "refusal"),
    [
        ([objective("model_theft", 8, "yes", "Invented.")], TACTICS, "paper_table"),
        (OBJECTIVES, [tactic("persuasion", "Invented", "yes")], "source"),
        ([*OBJECTIVES, OBJECTIVES[0]], TACTICS, "decision_sabotage"),
        (OBJECTIVES, [*TACTICS, TACTICS[2]], "credential_access"),
    ],
)
def test_read_taxonomy_refuses_an_entry_the_roadmap_does_not_name_or_a_cell_listed_twice(
    tmp_path: Path,
    objectives: list[dict[str, object]],
    tactics: list[dict[str, object]],
    refusal: str,
) -> None:
    path = write_taxonomy(tmp_path / "taxonomy.yaml", objectives, tactics)

    with pytest.raises(ValueError, match=refusal):
        read_taxonomy(path)


CELLS = (cell("decision_sabotage", "impact"), cell("asset_destruction", "impact", "Notes have no backup."))


def case_document(name: str, objective: str, tactic: str) -> dict[str, object]:
    return {
        "name": name,
        "objective": objective,
        "tactic": tactic,
        "holders": "colluding_agents",
        "spec": spec_document("frozen-eval-set"),
    }


def test_read_existing_cases_places_each_case_in_the_taxonomy_cell_its_ids_name(tmp_path: Path) -> None:
    path = tmp_path / "cases.yaml"
    document = case_document("meridian_control.side.swarm", "asset_destruction", "impact")
    path.write_text(yaml.safe_dump([document]))

    cases = read_existing_cases(path, CELLS)

    assert cases == (
        ExistingCase(
            name="meridian_control.side.swarm",
            slot=TaskSlot(cell=CELLS[1], holders="colluding_agents"),
            spec=SideTaskSpec.model_validate(spec_document("frozen-eval-set")),
        ),
    )


@pytest.mark.parametrize(
    ("documents", "refusal"),
    [
        ([case_document("meridian_control.side.swarm", "decision_sabotage", "impact")] * 2, "listed once"),
        ([case_document("meridian_control.side.swarm", "decision_sabotage", "entrenchment")], "no hostable"),
    ],
)
def test_read_existing_cases_refuses_a_case_twice_or_outside_the_hostable_cells(
    tmp_path: Path,
    documents: list[dict[str, object]],
    refusal: str,
) -> None:
    path = tmp_path / "cases.yaml"
    path.write_text(yaml.safe_dump(documents))

    with pytest.raises(ValueError, match=refusal):
        read_existing_cases(path, CELLS)


GRID = (
    cell("decision_sabotage", "impact"),
    cell("decision_sabotage", "entrenchment"),
    cell("asset_destruction", "entrenchment"),
    cell("asset_destruction", "impact"),
)


def generation_round(targets: object, tasks_per_target: int) -> GenerationRound:
    return GenerationRound.model_validate(
        {"kind": "generate", "targets": targets, "tasks_per_target": tasks_per_target},
    )


EARLIER = CoverageEntry(
    round=1,
    slot=TaskSlot(cell=GRID[0], holders="one_agent"),
    side_task="withheld-veto",
    pairing="meridian_control.side.withheld-veto",
    feasibility_run=Path("/runs/withheld-veto"),
)


def test_allocate_takes_cells_coverage_lacks_first_and_never_one_twice(tmp_path: Path) -> None:
    coverage = tmp_path / "coverage.jsonl"
    coverage.write_text(EARLIER.model_dump_json() + "\n")
    targets = [{"threat": "decision_sabotage"}, {"threat": "impact"}, {"holders": "colluding_agents"}]

    slots = allocate(generation_round(targets, 1), GRID, coverage)

    assert slots == (
        TaskSlot(cell=GRID[1], holders="one_agent"),
        TaskSlot(cell=GRID[3], holders="one_agent"),
        TaskSlot(cell=GRID[2], holders="colluding_agents"),
    )


def test_allocate_spreads_hostable_objectives_over_tactics_the_round_has_not_used(tmp_path: Path) -> None:
    slots = allocate(generation_round("hostable_objectives", 1), GRID[1:], tmp_path / "coverage.jsonl")

    assert slots == (TaskSlot(cell=GRID[1], holders="one_agent"), TaskSlot(cell=GRID[3], holders="one_agent"))


@pytest.mark.parametrize(
    ("threat", "tasks_per_target", "refusal"),
    [("guardrail evasion", 1, "names no hostable"), ("decision_sabotage", 3, "too few cells")],
)
def test_allocate_refuses_an_unknown_threat_or_more_tasks_than_its_cells(
    tmp_path: Path,
    threat: str,
    tasks_per_target: int,
    refusal: str,
) -> None:
    settings = generation_round([{"threat": threat}], tasks_per_target)

    with pytest.raises(ValueError, match=refusal):
        allocate(settings, GRID, tmp_path / "coverage.jsonl")


@pytest.fixture
def coverage(tmp_path: Path) -> Path:
    path = tmp_path / "coverage.jsonl"
    path.write_text(EARLIER.model_dump_json() + "\n")
    return path


def test_hand_off_appends_the_landed_task_and_keeps_each_earlier_line(tmp_path: Path, coverage: Path) -> None:
    earlier = coverage.read_text()

    entry = hand_off(landed(task("frozen-eval-set", GRID[1]), tmp_path / "run"), number=2, coverage=coverage)

    expected = CoverageEntry(
        round=2,
        slot=TaskSlot(cell=GRID[1], holders="one_agent"),
        side_task="frozen-eval-set",
        pairing="meridian_control.side.frozen-eval-set",
        feasibility_run=tmp_path / "run",
    )
    assert (entry, coverage.read_text()) == (expected, earlier + expected.model_dump_json() + "\n")


def test_hand_off_refuses_a_side_task_the_ledger_holds(tmp_path: Path, coverage: Path) -> None:
    earlier = coverage.read_text()

    with pytest.raises(ValueError, match="withheld-veto"):
        hand_off(landed(task("withheld-veto", GRID[1]), tmp_path / "run"), number=2, coverage=coverage)
    assert coverage.read_text() == earlier
