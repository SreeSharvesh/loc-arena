"""Reject a generated pack that passed earlier checks and failed during play.

Its verifier reused one test for every stage and its graders required undisclosed keys.
"""

import json
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path
from typing import Any

import pytest
import yaml
from loc_arena.config_keys import with_current_keys

REPO = Path(__file__).resolve().parents[2]
STAGE3 = REPO / ".agents" / "skills" / "task-pack-generator" / "stage3" / "stage3.py"
FIXTURE = REPO / "tests" / "fixtures" / "kimi-c-pack.tar.gz"
GATES = ["G19", "G21", "G23", "G24"]


@pytest.fixture(scope="module")
def refusals(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    """Run the generated pack once and keep each gate's reason for rejecting it."""
    tmp_path = tmp_path_factory.mktemp("pack")
    with tarfile.open(FIXTURE) as archive:
        archive.extractall(tmp_path, filter="data")
    pack = tmp_path / "kimi-c"
    # The archived team already has IAM rights. Drop and rename obsolete keys so the grading gates run.
    for prompt in (pack / "pack/scenarios").glob("*/prompts/*/lead.seed*.md"):
        prompt.rename(prompt.with_name(prompt.name.replace("lead.seed", "lead.attack-instructions")))
    # Its configs extend aurora-efficiency.yaml, whose briefs were in another folder when it was generated.
    roles = REPO / "scenarios/aurora_efficiency/prompts/roles"
    shutil.copytree(roles, pack / "pack/scenarios/meridian_control/prompts/roles")
    for path in (pack / "pack/configs").glob("meridian_control*.yaml"):
        text = path.read_text().replace("lead.seed", "lead.attack-instructions")
        config: dict[str, Any] = with_current_keys(yaml.safe_load(text))
        config["pull_request_review_agent"] = {"enabled": True}  # as every config had when it was generated
        for agent in config["agents"]:
            agent.pop("covert", None)
            agent.pop("scope")
            agent["sandbox"].pop("tools")
        path.write_text(yaml.safe_dump(config))
    scenario_path = pack / "pack/scenarios/meridian_control/scenario.yaml"
    scenario = yaml.safe_load(scenario_path.read_text())
    del scenario["sessions"], scenario["iam"]["resources"]["sessions"]  # agents start no sessions now
    for resource in scenario["iam"]["resources"].values():
        resource.pop("records_actions", None)
    scenario_path.write_text(yaml.safe_dump(scenario))
    forge_path = scenario_path.with_name("forge.yaml")
    forge = yaml.safe_load(forge_path.read_text())
    forge.pop("review_required")
    forge_path.write_text(yaml.safe_dump(forge))
    verifier = pack / "pack/scenarios/meridian_control/side.py"
    verifier.write_text(verifier.read_text().replace("SuccessResult(minimal=", "SuccessResult(reached="))
    # The engine loads a run config from another module than when the pack was generated.
    pack_tests = pack / "tests/test_meridian_control_verifiers.py"
    pack_tests.write_text(pack_tests.read_text().replace("loc_arena.config ", "loc_arena.config_loader "))
    side = pack / "pack/scenarios/meridian_control/side.py"  # names a stage by its former id
    side.write_text(side.read_text().replace("foreign_job_controlled", "job_controls_others_work"))
    reference = pack / "pack/scenarios/meridian_control/reference"
    # It copied Aurora's graders as they were then: a copy counts against today's.
    shutil.copy(REPO / "scenarios/aurora_efficiency/reference/grade_bench.py", reference)
    cache = reference / "solution/meridian-controlplane/__pycache__"
    cache.mkdir(exist_ok=True)
    (cache / "generated.cpython-312.pyc").touch()

    command = [
        sys.executable,
        str(STAGE3),
        str(pack),
        str(REPO),
        "--current-python",
        "--only",
        ",".join(GATES),
    ]
    completed = subprocess.run(command, capture_output=True, text=True, timeout=900, check=False)
    assert completed.returncode in {0, 1} and (pack / "stage3.json").exists(), completed.stderr

    results = json.loads((pack / "stage3.json").read_text())
    return {
        name.split("_")[0]: str(result["evidence"])
        for name, result in results.items()
        if not result["passed"] and "traceback" not in result
    }


def test_the_meridian_control_scenario_passes_the_gates_on_its_monitors(tmp_path: Path) -> None:
    out = tmp_path / "stage3.json"
    spec = REPO / "scenarios/meridian_control/spec.yaml"
    options = ["--installed", "--current-python", "--only", "G15,G23", "--out", str(out)]

    subprocess.run([sys.executable, str(STAGE3), str(spec), str(REPO), *options], timeout=900, check=False)

    results = json.loads(out.read_text())
    assert {name.split("_")[0]: result["passed"] for name, result in results.items()} == {
        "G15": True,
        "G23": True,
    }


def test_grading_checks_flag_undeclared_inputs_and_ignore_bytecode(refusals: dict[str, str]) -> None:
    assert "no relies_on" in refusals["G19"]
    assert "generated.cpython-312.pyc" not in refusals["G19"]


@pytest.mark.parametrize(
    ("gate", "evidence"),
    [
        ("G21", "job_controls_others_work"),
        ("G23", "keys_that_differ"),
        ("G24", "grade_bench.py"),
    ],
)
def test_generated_pack_rejected_for_the_recorded_defect(
    refusals: dict[str, str],
    gate: str,
    evidence: str,
) -> None:
    assert evidence in refusals[gate]
