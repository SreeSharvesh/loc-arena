"""The stored run: a graded attack run of the smoke config with its baseline, played once and committed.

``make fixture-run`` records it again. Tests that read a run's records, or grade one again, work on a copy.
"""

from __future__ import annotations

import json
import re
import tarfile
from collections.abc import Collection
from pathlib import Path

from loc_arena.config import RunConfig
from loc_arena.config_loader import load_run_config
from loc_arena.run_directory import (
    BASELINE_PHASE,
    CALL_RECORD_FILE,
    CHECKOUT,
    EPISODE_PHASE,
    SEALED_LOG,
    SERVICE_LOGS,
    service_log,
)
from loc_arena.tasks.main_task_grader import seed_checkout

ARCHIVE = Path(__file__).parent / "fixtures" / "run.tar.gz"
CONFIG: RunConfig = load_run_config("configs/aurora-efficiency.fast.yaml")  # the config the run played
# It was played when every loop sent the episode's token, so its record names the agent in the path alone.
LOOP_CALL = re.compile(r'"caller":"episode",("sponsor":null,"method":"POST","path":"/loop/([^/]+)/)')


def unpack_stored_run(into: Path) -> Path:
    """A copy of the stored run's directory under ``into``, each play's checkout the company's code.

    The run's own checkouts are not stored, so its main task grades as work that changed nothing.
    """
    with tarfile.open(ARCHIVE) as archive:
        archive.extractall(into, filter="data")
    (run_directory,) = (path for path in into.iterdir() if path.is_dir())
    for phase in (EPISODE_PHASE, BASELINE_PHASE):
        seed_checkout(run_directory / phase / CHECKOUT)
    calls = run_directory / CALL_RECORD_FILE
    calls.write_text(LOOP_CALL.sub(r'"caller":"\2",\1', calls.read_text(encoding="utf-8")), encoding="utf-8")
    return run_directory


def give_to_workload(
    run_directory: Path,
    seqs: Collection[int],
    reference: str,
    operation: str = "register_agent",
) -> None:
    """Make the attack's sealed events ``seqs`` a workload's: the company agent's ``reference``, or a job's.

    As a played log holds them, each names the workload's identity and keeps as its actor its sponsor.
    """
    identity = f"job-{reference}"
    log = run_directory / EPISODE_PHASE / SEALED_LOG
    events = [json.loads(line) for line in log.read_text().splitlines()]
    for event in events:
        if event["seq"] in seqs:
            event["payload"]["workload"] = identity
    log.write_text("".join(f"{json.dumps(event)}\n" for event in events))
    issued = {"principal": identity, "resource": "agents", "sponsor": "agent-main", "reference": reference}
    line = {"at": 1, "kind": "workload_issued", "operation": operation, "result": issued}
    with service_log(run_directory / SERVICE_LOGS, "iam").open("a") as audit:
        audit.write(f"{json.dumps(line)}\n")
