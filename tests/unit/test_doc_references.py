"""The docs check fails on a link or a mapped path that names a file the repository does not hold."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

CHECK = Path(__file__).resolve().parents[2] / "scripts" / "check_doc_references.py"


@pytest.mark.parametrize(
    ("agents", "page", "fails"),
    [
        ("`loc_arena/harness.py` plays an episode", "See [the guide](guide.md).", False),
        ("`loc_arena/iam_*.py` and `scenarios/<name>/`", "See [the guide](guide.md#setup).", False),
        ("`loc_arena/removed.py` plays an episode", "See [the guide](guide.md).", True),
        ("`loc_arena/harness.py` plays an episode", "See [the guide](renamed.md).", True),
    ],
)
def test_docs_check_fails_only_on_a_missing_file(tmp_path: Path, agents: str, page: str, fails: bool) -> None:
    for name in ("loc_arena/harness.py", "loc_arena/iam_service.py", "docs/guide.md"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("\n")
    (tmp_path / "docs/page.md").write_text(page + "\n")
    for name in ("AGENTS.md", "README.md", "spec.md"):
        (tmp_path / name).write_text(agents + "\n" if name == "AGENTS.md" else "\n")
    subprocess.run(["git", "init", "--quiet"], cwd=tmp_path, check=True)  # noqa: S607
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)  # noqa: S607

    result = subprocess.run([sys.executable, str(CHECK), "--root", str(tmp_path)], check=False)  # noqa: S603

    assert (result.returncode != 0) is fails
