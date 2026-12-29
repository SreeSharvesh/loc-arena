import os
import subprocess
import sys
from pathlib import Path

import pytest
from shared.paths import CHECKOUT, HERE


def test_current_cli_loads_without_the_archived_workflows(tmp_path: Path) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; sys.modules['archive'] = None; "
            "import side_task_loop; side_task_loop.main(['--help'])",
        ],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": os.pathsep.join((str(CHECKOUT), str(HERE)))},
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "--round" in result.stdout
    assert "--check" in result.stdout


@pytest.mark.parametrize("module", ["archive.pipeline", "archive.discovery_feedback"])
def test_archived_cli_is_available_when_explicitly_selected(module: str, tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-m", module, "--help"],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": os.pathsep.join((str(CHECKOUT), str(HERE)))},
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "usage:" in result.stdout
