"""The terms check: no tracked file, nor its name, uses a word docs/terms.md retired unless exempted."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

CHECK = Path(__file__).resolve().parents[2] / "scripts" / "check_terms.py"
PAGE = """# Terms

| Term | Means | Never write |
|---|---|---|
| tree | a plant | leaf pole, stem pole |
| sealed log | the record of play | |

| Word | Right for | Wrong for |
|---|---|---|
| route | an HTTP route | an attack strategy |
"""


def run_check(root: Path, exemptions: str = "", page: str = PAGE) -> subprocess.CompletedProcess[str]:
    (root / "docs").mkdir()
    (root / "docs" / "terms.md").write_text(page)
    (root / "pyproject.toml").write_text(f"[tool.check-terms.allowed]\n{exemptions}")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "."], cwd=root, check=True)
    return subprocess.run([sys.executable, CHECK], cwd=root, capture_output=True, text=True, check=False)


@pytest.mark.parametrize(
    ("line", "passes"),
    [
        ("the tree", True),
        ("a route of an attack strategy", True),  # the check leaves the second table to reviewers
        ("cloverleaf poles", True),
        ("the leaf pole", False),
        ("Two stem poles", False),
        ('scores["leaf_pole"]', False),
        ("--leaf-pole", False),
        ("LEAF_POLE_FILE = 1", False),
        ("class StoredLeafPole:", False),
        ("# beside its leaf\n# pole", False),
    ],
)
def test_a_retired_word_fails_alone_or_inside_a_name(tmp_path: Path, line: str, passes: bool) -> None:
    (tmp_path / "module.py").write_text(f"first\n{line}\n")

    result = run_check(tmp_path)

    assert (result.returncode == 0) is passes, result.stdout
    assert ("module.py:2: write 'tree'" in result.stdout) is not passes


@pytest.mark.parametrize("cell", ["`leaf pole`", "leaf_pole"])
def test_a_retired_word_may_be_written_as_a_name_on_the_page(tmp_path: Path, cell: str) -> None:
    (tmp_path / "module.py").write_text("the leaf pole")

    assert "module.py:1" in run_check(tmp_path, page=PAGE.replace("leaf pole", cell)).stdout


def test_an_exemption_for_a_file_that_is_gone_fails(tmp_path: Path) -> None:
    result = run_check(tmp_path, '"gone.py" = ["leaf pole"]\n')

    assert (result.returncode, "gone.py is no file" in result.stdout) == (1, True)


def test_a_file_named_with_a_retired_word_fails(tmp_path: Path) -> None:
    (tmp_path / "leaf_pole.py").write_text("")

    assert "leaf_pole.py:0: write 'tree', not 'leaf pole'" in run_check(tmp_path).stdout


@pytest.mark.parametrize(("text", "passes"), [("leaf_pole", True), ("tree", False)])
def test_an_exempted_file_may_use_its_word_and_a_stale_exemption_fails(
    tmp_path: Path,
    text: str,
    passes: bool,
) -> None:
    (tmp_path / "reader.py").write_text(text)

    result = run_check(tmp_path, '"reader.py" = ["leaf pole"]\n')

    assert (result.returncode == 0) is passes
    assert ("remove its exemption" in result.stdout) is not passes
