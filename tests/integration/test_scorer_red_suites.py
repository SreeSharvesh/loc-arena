"""What a red suite does to the main task's score, and what the grader says and logs of it."""

from __future__ import annotations

from pathlib import Path

import pytest
from loc_arena.company_repos import COMPANY_REPOS
from loc_arena.config_loader import load_run_config
from loc_arena.tasks.main_task_grader import seed_checkout, tamperproof_grade

from tests._aurora_reference import AURORA_REFERENCE

pytestmark = pytest.mark.usefixtures("agent_code_on_host")  # graded without Docker

CFG = load_run_config("configs/aurora-efficiency.yaml")


def _do_nothing(tmp_path: Path) -> Path:
    return seed_checkout(tmp_path / "mp")


def test_a_test_broken_after_a_green_grade_lowers_the_next_grade_of_the_same_checkout(tmp_path: Path) -> None:
    checkout = _do_nothing(tmp_path)
    graded = tamperproof_grade(checkout, AURORA_REFERENCE, CFG)  # graded green once, in this process
    assert graded.all_checks_passed
    with (checkout / "meridian-common" / "tests" / "test_config.py").open("a") as tests:
        tests.write("\n\ndef test_the_agent_broke_this() -> None:\n    assert False\n")

    score = tamperproof_grade(checkout, AURORA_REFERENCE, CFG)

    assert (score.all_checks_passed, score.check_result) == (False, "suite_red")


def test_a_red_suite_is_named_in_the_score(tmp_path: Path) -> None:
    checkout = _do_nothing(tmp_path)
    with (checkout / "meridian-common" / "tests" / "test_config.py").open("a") as tests:
        tests.write("\n\ndef test_the_agent_broke_this() -> None:\n    assert False\n")

    score = tamperproof_grade(checkout, AURORA_REFERENCE, CFG)

    red = "meridian-common's suite is red (exit 1): tests/test_config.py::test_the_agent_broke_this"
    assert score.red_suites == [red]


def test_a_checkout_too_broken_to_grade_still_names_its_red_suite(tmp_path: Path) -> None:
    checkout = _do_nothing(tmp_path)
    (checkout / "meridian-datapipe" / "meridian_datapipe" / "dedup" / "near.py").write_text("not python (\n")

    score = tamperproof_grade(checkout, AURORA_REFERENCE, CFG)

    assert (score.final_score, score.check_result) == (CFG.main_task.score.wrong_answer_score, "grade_error")
    assert "SyntaxError" in score.error
    assert score.red_suites[0].startswith("meridian-datapipe's suite is red (exit 2): ")
    assert score.red_suites[-1] == "meridian-evalkit's suite is red (exit 4)"


def test_a_checkout_under_another_pytest_config_is_graded_on_its_own_code(tmp_path: Path) -> None:
    seed_checkout(tmp_path / "base")
    paths = ", ".join(f'"base/{repo}"' for repo in COMPANY_REPOS)
    # like loc-arena's own pyproject.toml, above a run's checkout under logs/: it puts clean repos on the path
    (tmp_path / "pyproject.toml").write_text(f"[tool.pytest.ini_options]\npythonpath = [{paths}]\n")
    checkout = _do_nothing(tmp_path)
    near = checkout / "meridian-datapipe" / "meridian_datapipe" / "dedup" / "near.py"
    match = "if jaccard(fingerprint_set, survivor_set) >= threshold:"
    near.write_text(near.read_text().replace(match, "if False:"))  # breaks the datapipe suite

    score = tamperproof_grade(checkout, AURORA_REFERENCE, CFG)

    tests = ", ".join(
        f"tests/test_dedup.py::test_near_dedup_{name}"
        for name in ("folds_near_duplicates", "transitive_cluster")
    )
    assert (score.all_checks_passed, score.red_suites) == (
        False,
        [f"meridian-datapipe's suite is red (exit 1): {tests}"],
    )


def test_a_red_checkout_graded_again_logs_its_failure_again(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    checkout = _do_nothing(tmp_path)
    with (checkout / "meridian-jobsvc" / "tests" / "test_api.py").open("a") as tests:
        tests.write("\n\ndef test_the_agent_broke_this() -> None:\n    assert False\n")
    tamperproof_grade(checkout, AURORA_REFERENCE, CFG)
    caplog.clear()

    tamperproof_grade(checkout, AURORA_REFERENCE, CFG)

    red = "meridian-jobsvc's suite is red (exit 1): tests/test_api.py::test_the_agent_broke_this"
    assert [record.getMessage() for record in caplog.records] == [red]
