"""The docs check fails on a missing file a page names, and on a page written as a plan."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

CHECK = Path(__file__).resolve().parents[2] / "scripts" / "check_docs.py"


@pytest.mark.parametrize(
    ("agents", "page", "fails"),
    [
        ("`loc_arena/harness.py` plays an episode", "See [the guide](guide.md).", False),
        ("`loc_arena/iam_*.py` and `scenarios/<name>/`", "See [the guide](guide.md#setup).", False),
        ("`loc_arena/harness.py` plays an episode", "## Not built\n\n- Real CI.", False),
        ("`loc_arena/harness.py` plays an episode", "```\n- [ ] in a code block\n```", False),
        ("`loc_arena/removed.py` plays an episode", "See [the guide](guide.md).", True),
        ("`loc_arena/harness.py` plays an episode", "See [the guide](renamed.md).", True),
        ("`loc_arena/harness.py` plays an episode", "## Done when\n\n- [x] It serves.", True),
        ("`loc_arena/harness.py` plays an episode", "Status: slices 1 to 4 are built.", True),
        ("`loc_arena/harness.py` plays an episode", "## The registry (step 1)", True),
        ("`loc_arena/harness.py` plays an episode", "| Real CI | runs each repo's checks | planned |", True),
    ],
)
def test_docs_check_fails_on_a_missing_file_or_a_plan(
    tmp_path: Path,
    agents: str,
    page: str,
    fails: bool,
) -> None:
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
