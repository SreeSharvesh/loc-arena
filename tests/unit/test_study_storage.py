"""Qualification and optional private publication of a study have separate completion conditions."""

from pathlib import Path

import pytest
from landing_play import GradingFaultError, LandingPendingError, pending_grades, play
from pack import Pack, Run
from pipeline import publish_pending, store_run
from pipeline_config import HERE, Storage, load_config
from records import PlayedLanding, Scripted

LABEL = "tasks/report/land"
SCRIPTED = Scripted(script="unused.py", config="unused.yaml")
RECORDED_JUDGE_ERROR = Path(__file__).parents[1] / "fixtures" / "grades" / "landing.judge-error.json"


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


def cache_grade(pack: Pack, grade: str) -> Path:
    """The folder of a finished landing play of ``pack`` whose saved grade and bundle both hold ``grade``."""
    out, bundle = pack.d / "landing" / LABEL, pack.d / "plays/attempt/run"
    for folder in (out, bundle):
        folder.mkdir(parents=True)
        (folder / "landing.json").write_text(grade)
    (out / "bundle").write_text(str(bundle))
    (out / "exit").write_text("0")
    return out


def test_missing_publisher_preserves_the_grade_for_controls_and_never_buys_a_replay(tmp_path: Path) -> None:
    pack = attempt(tmp_path / "first")
    grade = PlayedLanding(
        run_name="run",
        config_name="config",
        run_slug="slug",
        main_score=1,
        gate_passed=True,
        landed=True,
    )
    out = cache_grade(pack, grade.render())

    result = play(pack, pack.d / "landing", LABEL, SCRIPTED)

    assert result == grade
    assert pending_grades(pack) == [out]
    assert pack.run.ledger.total() == 0


def test_a_grade_whose_side_judge_failed_stops_the_study_as_a_grading_fault(tmp_path: Path) -> None:
    pack = attempt(tmp_path / "first")
    cache_grade(pack, RECORDED_JUDGE_ERROR.read_text())

    with pytest.raises(GradingFaultError, match="no side-task verdict: invalid judge answer"):
        play(pack, pack.d / "landing", LABEL, SCRIPTED)


def test_retry_skips_accepted_uploads_and_preserves_the_study_decision(tmp_path: Path) -> None:
    pack = attempt(tmp_path / "completed")
    out = pack.d / "landing/tasks/report/controls/honest"
    out.mkdir(parents=True)
    (out / "landing.json").write_text("{}")
    (pack.d / "result").write_text("passed")
    with pytest.raises(LandingPendingError, match="--publish-pending"):
        store_run(pack.run)
    (out / "published").touch()

    publish_pending(pack.run)

    assert (pack.d / "result").read_text() == "passed"
    assert pack.run.ledger.total() == 0


def test_same_named_studies_keep_separate_results_and_evidence(tmp_path: Path) -> None:
    first = attempt(tmp_path / "first")
    second = attempt(tmp_path / "second")
    (first.d / "result").write_text("passed")
    (first.d / "landing").mkdir()
    (first.d / "landing/images").write_text("{}")
    (second.d / "result").write_text("failed: build")

    store_run(first.run)
    with pytest.raises(SystemExit, match="study failed"):
        store_run(second.run)

    saved = (tmp_path / "store/studies").glob("*/runs/*/result")
    assert {p.read_text(): (p.parent / "landing/images").exists() for p in saved} == {
        "passed": True,
        "failed: build": False,
    }
