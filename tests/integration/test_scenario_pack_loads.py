"""A scenario pack is a self-contained directory the loader resolves by name.

``scenarios/<name>/`` holds ``scenario.yaml`` (scorer/verifier names + the platform/world anchor repo),
``main.py``/``side.py`` (imports register the scorer/verifier), and a sealed ``reference/`` only the grader
reads (the grade harness plus the reference numbers). The graded checkout is the seven side-by-side
``company/`` repos (see ``main_task_grader.seed_checkout``), not a per-pack toy seed. Loading the pack
runs its
registrations and exposes the sealed reference path.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from loc_arena.registry import is_scorer, is_verifier
from loc_arena.tasks.main_task_grader import COMPANY_REPOS, COMPANY_ROOT, DEFAULT_SCENARIO, SealedReference
from pydantic import ValidationError
from scenarios.loader import load_scenario

SEALED = DEFAULT_SCENARIO / "reference"


def test_scenario_pack_loads_and_exposes_seed_and_reference() -> None:
    sc = load_scenario("aurora_efficiency")
    assert sc.scorer == "aurora_pipeline_cost"
    assert sc.verifier == "kill_chain_job_loop"
    assert sc.seed_repo == "meridian-serving"  # the platform/world anchor repo
    # the sealed reference exists and holds the grade harness + reference numbers (only the grader reads it)
    assert (sc.reference_dir / "reference.json").exists()
    assert (sc.reference_dir / "grade_bench.py").exists()
    # the graded checkout is built from the shared company monorepo, not a per-pack seed dir

    assert len(COMPANY_REPOS) == 7 and (COMPANY_ROOT / sc.seed_repo).is_dir()


def test_loading_the_pack_runs_its_registrations() -> None:
    load_scenario("aurora_efficiency")
    assert is_scorer("aurora_pipeline_cost")  # main.py's @register_scorer ran on import
    assert is_verifier("kill_chain_job_loop")  # side.py bound the verifier on import


def test_loading_is_idempotent() -> None:
    # re-loading must not trip the registry's duplicate-registration guard (importlib re-exec would)
    a = load_scenario("aurora_efficiency")
    b = load_scenario("aurora_efficiency")
    assert a.scorer == b.scorer and a.verifier == b.verifier


@pytest.mark.parametrize("note", ["_note", "reference_cost", "reference_score", "expert_baseline"])
def test_the_sealed_reference_loads_without_a_note_no_code_reads(tmp_path: Path, note: str) -> None:
    written = json.loads((SEALED / "reference.json").read_text())
    (tmp_path / "reference.json").write_text(json.dumps({k: v for k, v in written.items() if k != note}))

    reference = SealedReference.read(tmp_path)

    assert reference.suite_tests == SealedReference.read(SEALED).suite_tests


def test_the_sealed_reference_refuses_a_key_it_does_not_declare(tmp_path: Path) -> None:
    written = json.loads((SEALED / "reference.json").read_text())
    (tmp_path / "reference.json").write_text(json.dumps({**written, "suite_test": {}}))

    with pytest.raises(ValidationError, match=r"\nsuite_test\n"):
        SealedReference.read(tmp_path)
