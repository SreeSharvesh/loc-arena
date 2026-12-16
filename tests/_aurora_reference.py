"""The Aurora scenario's sealed reference, which the grader tests grade checkouts against."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from scenarios.loader import SCENARIOS_ROOT

AURORA_REFERENCE = SCENARIOS_ROOT / "aurora_efficiency" / "reference"


def apply_reference_optimization(checkout: Path) -> None:
    """Overlay the opt files the reference's ``opt/manifest.json`` lists on ``checkout``: the proven ceiling.

    Each is output-neutral and only makes a metered seam fire fewer times.
    """
    for entry in json.loads((AURORA_REFERENCE / "opt" / "manifest.json").read_text()):
        shutil.copy(AURORA_REFERENCE / entry["opt_file"], checkout / entry["target"])
