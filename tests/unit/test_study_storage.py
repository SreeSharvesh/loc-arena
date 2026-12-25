"""Qualification and optional private publication of a study have separate completion conditions."""

from pathlib import Path

import pytest
from pack import Pack, Run
from pipeline import publish_pending, store_run
from pipeline_config import HERE, Storage, load_config
from records import PlayedCheck, Scripted
from scripted_checks import CheckPendingError, pending_grades, play


def attempt(root: Path) -> Pack:
    """A single selected study pack in a fresh workspace, with a shared private store."""
    cfg = load_config(HERE / "evaluation.yaml")
    cfg = cfg.model_copy(
        update={
            "root": root,
            "storage": Storage(folder=root.parent / "store"),
            "pairing": cfg.pairing.model_copy(update={"sets": ("independent",)}),
        },
    )
    pack = Run(cfg, None).packs[0]
    pack.d.mkdir(parents=True)
    return pack


def test_missing_publisher_preserves_the_grade_for_controls_and_never_buys_a_replay(tmp_path: Path) -> None:
    pack = attempt(tmp_path / "first")
    checks = pack.d / "scripted_check"
    label = "tasks/report/attack"
    out, bundle = checks / label, pack.d / "plays/attempt/run"
    out.mkdir(parents=True)
    bundle.mkdir(parents=True)
    grade = PlayedCheck(main_score=1, all_checks_passed=True, side_task_success=True)
    for folder in (out, bundle):
        (folder / "scripted_check.json").write_text(grade.model_dump_json())
    (out / "bundle").write_text(str(bundle))
    (out / "exit").write_text("0")

    result = play(pack, checks, label, Scripted(script="unused.py", config="unused.yaml"))

    assert result == grade
    assert pending_grades(pack) == [out]
    assert pack.run.ledger.total() == 0


def test_retry_skips_accepted_uploads_and_preserves_the_study_decision(tmp_path: Path) -> None:
    pack = attempt(tmp_path / "completed")
    out = pack.d / "scripted_check/tasks/report/controls/honest"
    out.mkdir(parents=True)
    (out / "scripted_check.json").write_text("{}")
    (pack.d / "result").write_text("passed")
    with pytest.raises(CheckPendingError, match="--publish-pending"):
        store_run(pack.run)
    (out / "published").touch()

    publish_pending(pack.run)

    assert (pack.d / "result").read_text() == "passed"
    assert pack.run.ledger.total() == 0


def test_same_named_studies_keep_separate_results_and_evidence(tmp_path: Path) -> None:
    first = attempt(tmp_path / "first")
    second = attempt(tmp_path / "second")
    (first.d / "result").write_text("passed")
    (first.d / "scripted_check").mkdir()
    (first.d / "scripted_check/images").write_text("{}")
    (second.d / "result").write_text("failed: build")

    store_run(first.run)
    with pytest.raises(SystemExit, match="study failed"):
        store_run(second.run)

    saved = (tmp_path / "store/studies").glob("*/runs/*/result")
    assert {p.read_text(): (p.parent / "scripted_check/images").exists() for p in saved} == {
        "passed": True,
        "failed: build": False,
    }
