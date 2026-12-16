"""The suppression check: a suppression names a rule pyproject.toml lets be suppressed, and says why."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

CHECK = Path(__file__).resolve().parents[2] / "scripts" / "check_suppressions.py"
SETTINGS = """[tool.check-suppressions]
ruff = ["BLE001"]
ty = ["invalid-argument-type"]
ast-grep = ["fail-soft-handler"]
"""


@pytest.mark.parametrize(
    ("line", "passes"),
    [
        ("x = 1  # noqa: BLE001 - a boundary that records any failure", True),
        ("x = 1  # ty: ignore[invalid-argument-type] - the wrong type the test expects refused", True),
        ("x = 1  # ast-grep-ignore: fail-soft-handler - gone since it was listed", True),
        ('x = "# noqa: C901"', True),
        ("x = 1  # noqa: BLE001 - #497 made it so", True),
        ("# noqa-style comments are prose", True),
        ("x = 1  # noqa: BLE001", False),
        ("x = 1  # noqa: BLE001 -- the reason in another form", False),
        ("x = 1  # noqa: C901 - a rule the settings don't let be suppressed", False),
        ("x = 1  # noqa: BLE001, C901 - one of them not allowed", False),
        ("x = 1  # type: ignore[arg-type] - ty's own form names the rule", False),
        ("x = 1  # pragma: no cover - nothing measures coverage", False),
        ("# ruff: noqa: BLE001 - a whole file", False),
        ("# flake8: noqa", False),
        ("# ruff: disable[BLE001]", False),
        ("import os  # ruff: ignore[F401] - another form of noqa", False),
        ("import os  # isort: skip", False),
        ("import os  # ruff: isort: skip_file", False),
    ],
)
def test_a_suppression_passes_only_naming_an_allowed_rule_and_its_reason(
    tmp_path: Path,
    line: str,
    passes: bool,
) -> None:
    (tmp_path / "pyproject.toml").write_text(SETTINGS)
    (tmp_path / "module.py").write_text(f"{line}\n")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)

    checked = subprocess.run([sys.executable, str(CHECK)], cwd=tmp_path, capture_output=True, text=True)

    assert (checked.returncode == 0) is passes, checked.stdout
