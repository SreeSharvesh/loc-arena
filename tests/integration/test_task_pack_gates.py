"""The task-pack skill's gates refuse a pack whose graders and verifiers carry the faults they exist to catch.

The fixture is a generated pack that passed the earlier gates and then failed in play: its verifier set every
stage from one test, its graders read JSON keys no agent is told, it copied main's graders, and its monitors
config drifted from main's.
"""

import json
import subprocess
import sys
import tarfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
STAGE3 = REPO / ".agents" / "skills" / "task-pack-generator" / "stage3" / "stage3.py"
FIXTURE = REPO / "tests" / "fixtures" / "kimi-c-pack.tar.gz"
GATES = ["G19", "G21", "G23", "G24"]


def test_gates_fail_a_pack_that_played_with_untold_keys_and_shared_stage_tests(tmp_path: Path) -> None:
    with tarfile.open(FIXTURE) as archive:
        archive.extractall(tmp_path, filter="data")
    pack = tmp_path / "kimi-c"
    solution = pack / "pack/scenarios/meridian_control/reference/solution/meridian-controlplane"
    cache = solution / "__pycache__"
    cache.mkdir(exist_ok=True)
    (cache / "generated.cpython-312.pyc").touch()

    command = [sys.executable, str(STAGE3), str(pack), str(REPO), "--only", ",".join(GATES)]
    subprocess.run(command, capture_output=True, text=True, timeout=900, check=False)

    results = json.loads((pack / "stage3.json").read_text())
    ran = {
        name: result for name, result in results.items() if not str(result["evidence"]).startswith("not run")
    }
    refused = {
        name.split("_")[0]
        for name, result in ran.items()
        if not result["passed"] and "traceback" not in result
    }
    assert refused == set(GATES)
    evidence = ran["G19_graders_rely_only_on_what_agents_are_told"]["evidence"]
    assert "generated.cpython-312.pyc" not in str(evidence)
