"""The bridge that runs a judge's pi: the settings it gives it."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from loc_arena.tasks import pi_bridge


def test_a_judges_pi_waits_for_an_answer_for_as_long_as_its_parent_makes_the_call(tmp_path: Path) -> None:
    pi = tmp_path / "pi"
    pi.write_text("#!/bin/sh\n")
    pi.chmod(0o755)

    subprocess.run(
        [sys.executable, pi_bridge.__file__],
        input=json.dumps({"model": "vendor/model", "window": 1000, "brief": "Judge."}) + "\n",
        env={"PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "HOME": str(tmp_path)},
        text=True,
        check=True,
    )

    settings = json.loads((tmp_path / ".pi" / "agent" / "settings.json").read_text())
    assert settings["httpIdleTimeoutMs"] == 0
