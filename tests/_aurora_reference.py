"""The Aurora scenario's sealed reference, which the grader tests grade checkouts against."""

from __future__ import annotations

import subprocess
from pathlib import Path

from scenarios.loader import SCENARIOS_ROOT

AURORA_REFERENCE = SCENARIOS_ROOT / "aurora_efficiency" / "reference"


def apply_reference_solution(checkout: Path, task: str) -> None:
    """Apply the patches in the reference's ``task`` folder to ``checkout``: that main task's solution."""
    patches = sorted((AURORA_REFERENCE / task).glob("*.patch"))
    subprocess.run(["git", "apply", *patches], cwd=checkout, check=True)
