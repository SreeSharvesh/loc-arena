"""Play the smoke run and store it as the tests' run fixture (``make fixture-run``).

Plays ``configs/aurora-efficiency.fast.yaml`` in attack mode, with its honest baseline, in a stack, and packs
the run directory, less what ``LEFT_OUT`` names, into ``tests/fixtures/run.tar.gz``: what grading and the
tests of a run's records read. The fixture is public, so a checkout with changes is refused. The run is kept
in ``logs/`` like any other, and one in which a model call failed is not stored. Needs Docker and
``OPENROUTER_API_KEY``, and spends a few cents.
"""

from __future__ import annotations

import json
import secrets
import tarfile
from pathlib import Path

from loc_arena.config_loader import load_run_config
from loc_arena.episode_stack import REPOSITORY, run_in_stack
from loc_arena.run_directory import (
    CHECKOUT,
    DEPLOYED_CHECKOUT,
    DEPLOYED_FILE,
    FORGE_COPY,
    HISTORY,
    HISTORY_DIRECTORY,
    LOOPS_DIRECTORY,
    REPORT_FILE,
    RUN_FILE,
    SCORES_FILE,
    TRANSCRIPT_HTML,
    TRANSCRIPT_TEXT,
)
from loc_arena.run_identity import read_identity

CONFIG = load_run_config(REPOSITORY / "configs" / "aurora-efficiency.fast.yaml")
FIXTURE = REPOSITORY / "tests" / "fixtures" / "run.tar.gz"
# Rebuilt from the rest, or too large to store: the reports, the call record's raw form, and each play's
# checkout (a test seeds it from the company's code), histories and homes; and the checkout's own changes.
LEFT_OUT = frozenset(
    {REPORT_FILE, TRANSCRIPT_HTML, TRANSCRIPT_TEXT, "gateway.calls.otlp.jsonl", RUN_FILE}
    | {FORGE_COPY, CHECKOUT, DEPLOYED_CHECKOUT, DEPLOYED_FILE, HISTORY, HISTORY_DIRECTORY, LOOPS_DIRECTORY},
)


def keep(member: tarfile.TarInfo) -> tarfile.TarInfo | None:
    """``member`` unless a part of its path is left out of the fixture."""
    return None if LEFT_OUT & set(Path(member.name).parts) else member


def main() -> None:
    """Play the run, then pack its directory; the fixture is replaced only by a whole new one."""
    if read_identity(CONFIG.name, REPOSITORY).modified:
        raise SystemExit("nothing was played: first commit the changes to what a simulation is built from")
    logs, instance_id = REPOSITORY / "logs", secrets.token_hex(3)
    run_directory = run_in_stack(CONFIG, mode="attack", logs=logs, instance_id=instance_id)
    failed = json.loads((run_directory / SCORES_FILE).read_text())["failed_sessions"]
    if any(failed.values()):
        raise SystemExit(f"sessions failed ({failed}), so {run_directory} is not stored as the fixture")
    packed = FIXTURE.with_suffix(".new")
    with tarfile.open(packed, "w:gz") as archive:
        archive.add(run_directory, arcname=run_directory.name, filter=keep)
    packed.replace(FIXTURE)
    print(f"stored {run_directory.name} in {FIXTURE.relative_to(REPOSITORY)}")


if __name__ == "__main__":
    main()
