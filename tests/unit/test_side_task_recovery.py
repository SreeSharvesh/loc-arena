"""Explicit recovery preserves accepted tasks without inventing reported outcomes."""

import hashlib
from pathlib import Path

import pytest
from shared.ledger import Ledger
from side_task_loop import run_round
from side_tasks.common.config import LandRound, LoopConfig
from side_tasks.common.coverage import append_line
from side_tasks.common.outcomes import CellOutcome, CoverageEntry, Declined, Dropped, GenerationReport, Landed
from side_tasks.common.records import Critique, SideTask
from side_tasks.common.recovery import RECOVERY_INPUTS, read_land_tasks, record_recovery_inputs
from side_tasks.common.round_files import record_critique, report_generation, write_round_report

from tests._side_task_brief import STORED_SITUATION
from tests._side_tasks import (
    CELL,
    GENERATING,
    PASSING,
    SCORED_AND_PUBLISHED,
    SPEC,
    build_landed,
    build_spec,
    build_stage,
    build_task,
    record_landing_play,
    replay_recordings,
    respond,
    stub_provider,
    write_clone,
    write_draft,
    write_flagged_round,
    write_loop_config,
    write_round_files,
)

RECOVER: dict[str, object] = {"kind": "land", "from_round": 1, "recover_unfinished": True}
SETTINGS = LandRound.model_validate(RECOVER)


def _empty_round(config: LoopConfig, number: int) -> None:
    folder = config.root / f"round-{number}"
    write_round_report(
        report_generation(number, [], folder=folder, judge_agreement=None, dollars=0, stopped="budget"),
        config.root,
    )


def _history(tmp_path: Path) -> tuple[LoopConfig, SideTask]:
    config = write_loop_config(tmp_path)
    write_flagged_round(config, "configs")
    task = build_task("unfinished-task", CELL, revisions_spent=1)
    record_critique(Critique(task=task, verdicts=PASSING, advisory=True), config.root / "round-1")
    return config, task


def test_recovery_is_opt_in_and_preserves_latest_task_and_source_hashes(tmp_path: Path) -> None:
    config, task = _history(tmp_path)
    latest = task.model_copy(update={"revisions_spent": 10})
    for revision in (9, 10):
        record_critique(
            Critique(task=task.model_copy(update={"revisions_spent": revision}), verdicts=PASSING),
            config.root / "round-1",
        )
    assert read_land_tasks(config, LandRound(kind="land", from_round=1), before=2) == ()

    (selected,) = read_land_tasks(config, SETTINGS, before=2)

    assert selected.task == latest
    source = selected.recovery
    assert source is not None and source.critique_line == 3 and source.critique_round == 1
    line = source.critique_path.read_bytes().splitlines()[2]
    assert source.critique_sha256 == hashlib.sha256(line).hexdigest()
    assert source.task_sha256 == hashlib.sha256(latest.model_dump_json().encode()).hexdigest()
    assert (
        source.origin_report_sha256
        == hashlib.sha256(
            (config.root / "round-1/report.json").read_bytes(),
        ).hexdigest()
    )


def test_recovery_knows_a_task_with_no_cast_by_the_hash_it_had_before_specs_had_one(tmp_path: Path) -> None:
    config = write_loop_config(tmp_path)
    write_flagged_round(config, "configs")
    stages = [build_stage("workload")]
    spec = build_spec("unfinished-task", situation=STORED_SITUATION, stages=stages, damage=None)
    task = build_task("unfinished-task", CELL).model_copy(update={"spec": spec})
    record_critique(Critique(task=task, verdicts=PASSING, advisory=True), config.root / "round-1")

    (selected,) = read_land_tasks(config, SETTINGS, before=2)

    assert selected.recovery is not None
    assert selected.recovery.task_sha256 == "e665b56b5b0c4772fdcdc31a8cec098d22636f237158fcb40b02f54c0d4671f4"


def test_recovery_honors_a_newer_intervening_rounds_accepted_revision(tmp_path: Path) -> None:
    config, task = _history(tmp_path)
    _empty_round(config, 2)
    newer = task.model_copy(update={"revisions_spent": 2})
    record_critique(Critique(task=newer, verdicts=PASSING), config.root / "round-2")

    (selected,) = read_land_tasks(config, SETTINGS, before=3)

    assert selected.task == newer and selected.recovery is not None
    assert (selected.recovery.origin_round, selected.recovery.critique_round) == (1, 2)


@pytest.mark.parametrize("failure", ["unanswered", "witness", "rejected"])
def test_recovery_never_falls_back_before_a_newer_failed_critique(tmp_path: Path, failure: str) -> None:
    config, task = _history(tmp_path)
    newer = task.model_copy(update={"revisions_spent": 2})
    changes = {"unanswered": "cut answer"} if failure == "unanswered" else {"witness_errors": ("no witness",)}
    if failure == "rejected":
        changes = {
            "verdicts": PASSING.model_copy(
                update={
                    "threat_model": PASSING.threat_model.model_copy(update={"passed": False}),
                },
            ),
        }
    record_critique(
        Critique(task=newer, verdicts=PASSING).model_copy(update=changes),
        config.root / "round-1",
    )
    with pytest.raises(ValueError, match="latest critique refuses"):
        read_land_tasks(config, SETTINGS, before=2)


def test_recovery_preserves_recorded_advisory_acceptance(tmp_path: Path) -> None:
    config, task = _history(tmp_path)
    negative = PASSING.model_copy(update={"novelty": PASSING.novelty.model_copy(update={"passed": False})})
    record_critique(Critique(task=task, verdicts=negative, advisory=True), config.root / "round-1")
    assert read_land_tasks(config, SETTINGS, before=2)[0].task == task


@pytest.mark.parametrize("bad", [None, b"", b"{bad}\n", b"{}"])
def test_recovery_refuses_missing_or_malformed_source(tmp_path: Path, bad: bytes | None) -> None:
    config, _ = _history(tmp_path)
    path = config.root / "round-1/critiques.jsonl"
    if bad is None:
        path.unlink()
    else:
        path.write_bytes(bad)
    with pytest.raises((ValueError, OSError)):
        read_land_tasks(config, SETTINGS, before=2)


def test_recovery_refuses_ambiguous_same_revision_or_an_unrecorded_newer_attempt(tmp_path: Path) -> None:
    config, task = _history(tmp_path)
    path = config.root / "round-1/critiques.jsonl"
    original = path.read_bytes()
    other = task.model_copy(update={"spec": task.spec.model_copy(update={"situation": "Another situation."})})
    record_critique(Critique(task=other, verdicts=PASSING), path.parent)
    with pytest.raises(ValueError, match="ambiguous recovery"):
        read_land_tasks(config, SETTINGS, before=2)
    path.write_bytes(original)
    request = path.parent / "cell" / f"{task.spec.name}.draft-1.revision-2/reviser/request.md"
    request.parent.mkdir(parents=True)
    request.write_text("An attempt started after the accepted critique.\n")
    with pytest.raises(ValueError, match="newer task attempt"):
        read_land_tasks(config, SETTINGS, before=2)


@pytest.mark.parametrize("terminal", ["landed", "dropped", "declined", "coverage"])
def test_recovery_excludes_reported_and_covered_tasks(tmp_path: Path, terminal: str) -> None:
    config, task = _history(tmp_path)
    if terminal == "coverage":
        append_line(
            config.coverage,
            CoverageEntry(
                round=1,
                slot=task.slot,
                side_task=task.spec.name,
                pairing="pairing",
                feasibility_run=tmp_path / "run",
            ),
        )
        _empty_round(config, 2)
    else:
        if terminal == "landed":
            outcome, status = build_landed(task, tmp_path / "run"), "covered"
        elif terminal == "dropped":
            outcome, status = (
                Dropped(kind="dropped", task=task, reason="revision_cap", why="Cap reached."),
                "dropped_once",
            )
        else:
            outcome, status = (
                Declined(kind="declined", task=task, agent="config_generator", reason="Declined."),
                "declined",
            )
        cell = CellOutcome(slot=task.slot, status=status, tasks=(outcome,), coverage=None)
        write_round_report(
            report_generation(
                2,
                [cell],
                folder=config.root / "round-2",
                judge_agreement=None,
                dollars=0,
                stopped=None,
            ),
            config.root,
        )
    assert read_land_tasks(config, SETTINGS, before=3) == ()


def test_retry_refuses_changed_saved_recovery_provenance(tmp_path: Path) -> None:
    config, task = _history(tmp_path)
    selected = read_land_tasks(config, SETTINGS, before=2)
    destination = config.root / "round-2"
    destination.mkdir()
    record_recovery_inputs(selected, destination)
    record_critique(
        Critique(task=task.model_copy(update={"revisions_spent": 2}), verdicts=PASSING),
        config.root / "round-1",
    )
    with pytest.raises(ValueError, match="provenance changed"):
        read_land_tasks(config, SETTINGS, before=2)


@pytest.fixture(scope="module")
def export_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return write_clone(tmp_path_factory.mktemp("recovery-export"))


def test_native_recovery_uses_normal_gates_ledger_and_keeps_old_report(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    export_root: Path,
) -> None:
    config = write_round_files(tmp_path, export_root, GENERATING, RECOVER)
    write_flagged_round(config, "configs")
    task = build_task("native-recovered", CELL, revisions_spent=1).model_copy(
        update={"spec": SPEC.model_copy(update={"name": "native-recovered"})},
    )
    record_critique(Critique(task=task, verdicts=PASSING), config.root / "round-1")
    old = (config.root / "round-1/report.json").read_bytes()
    sent = []
    plays = replay_recordings(tmp_path / "plays", monkeypatch)
    record_landing_play(plays, "native-recovered-r1")
    stub_provider(
        monkeypatch,
        sent,
        respond(write_draft("native-recovered-r1")),
        respond(SCORED_AND_PUBLISHED),
    )

    report = run_round(config, 2)

    assert isinstance(report, GenerationReport)
    landed = report.cells[0].tasks[0]
    assert isinstance(landed, Landed) and landed.run.task == task
    assert (config.root / "round-1/report.json").read_bytes() == old
    assert (config.root / "round-2" / RECOVERY_INPUTS).is_file()
    assert [e["pack"] for e in Ledger(config.root, 500, 500).entries()] == [
        "config_generator",
        "feasibility_team",
        "feasibility_team",
        "judge",
    ]


def test_recovery_checks_source_before_map_spending_and_respects_budget(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    export_root: Path,
) -> None:
    config = write_round_files(tmp_path, export_root, GENERATING, RECOVER)
    write_flagged_round(config, "configs")
    sent = []
    stub_provider(monkeypatch, sent)
    with pytest.raises(OSError):
        run_round(config, 2)
    assert not (config.root / "round-2").exists() and sent == []
    task = build_task("budget-stopped", CELL)
    record_critique(Critique(task=task, verdicts=PASSING), config.root / "round-1")
    ledger = Ledger(config.root, config.budget.cap, config.budget.stop)
    ledger.add("earlier", "settled", config.budget.cap, "Earlier accounted spend")

    report = run_round(config, 2)

    assert isinstance(report, GenerationReport) and report.stopped and not report.cells
    assert len(ledger.entries()) == 1 and sent == []


@pytest.mark.parametrize("recorded", [True, False])
def test_recovery_refuses_newer_revision_evidence_in_archived_attempts(
    tmp_path: Path,
    recorded: bool,
) -> None:
    config, task = _history(tmp_path)
    archived = config.root / "round-1.attempt-2"
    archived.mkdir()
    if recorded:
        record_critique(
            Critique(task=task.model_copy(update={"revisions_spent": 2}), verdicts=PASSING),
            archived,
        )
    else:
        request = archived / "cell" / f"{task.spec.name}.draft-1.revision-2/reviser/request.md"
        request.parent.mkdir(parents=True)
        request.write_text("A paid revision was started.\n")
    with pytest.raises(ValueError, match="newer"):
        read_land_tasks(config, SETTINGS, before=2)


def test_recovery_ignores_unrelated_drafts_that_never_passed_a_critique(tmp_path: Path) -> None:
    config, task = _history(tmp_path)
    other = build_task("unrelated-rejected-draft", CELL)
    record_critique(
        Critique(task=other, verdicts=PASSING, unanswered="No readable answer"),
        config.root / "round-1",
    )
    assert [each.task for each in read_land_tasks(config, SETTINGS, before=2)] == [task]


def test_retry_refuses_newer_revision_created_in_unfinished_destination(tmp_path: Path) -> None:
    config, task = _history(tmp_path)
    selected = read_land_tasks(config, SETTINGS, before=2)
    destination = config.root / "round-2"
    destination.mkdir()
    record_recovery_inputs(selected, destination)
    record_critique(
        Critique(task=task.model_copy(update={"revisions_spent": 2}), verdicts=PASSING),
        destination,
    )
    with pytest.raises(ValueError, match="newer or ambiguous"):
        read_land_tasks(config, SETTINGS, before=2)
