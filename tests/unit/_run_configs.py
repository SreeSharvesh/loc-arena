"""Every run config the repository tracks: each file of ``configs/`` but those a run config names.

Those are the environment, models, monitors and taxonomy files.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

NOT_RUN_CONFIGS = ("env.", "models.", "monitors.", "taxonomy.", "threat-taxonomy.")
TRACKED = subprocess.run(
    ["git", "ls-files", ":(glob)configs/*.yaml"],
    capture_output=True,
    text=True,
    check=True,
)
RUN_CONFIGS = [
    path for path in map(Path, TRACKED.stdout.split()) if not path.name.startswith(NOT_RUN_CONFIGS)
]
