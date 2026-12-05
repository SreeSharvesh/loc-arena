"""The docs check reports each missing file or anchor a page names, and each line written as a plan."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

CHECK = Path(__file__).resolve().parents[2] / "scripts" / "check_docs.py"


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    for name in ("loc_arena/harness.py", "loc_arena/iam_service.py"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("\n")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/guide.md").write_text("# Guide\n\n## Set up the stack\n")
    for name in ("AGENTS.md", "README.md", "spec.md"):
        (tmp_path / name).write_text(
            "`loc_arena/harness.py` and `loc_arena/iam_*.py` and `scenarios/<name>/`\n",
        )
    return tmp_path


def check(repository: Path, files: dict[str, str]) -> subprocess.CompletedProcess[str]:
    for name, text in files.items():
        (repository / name).write_text(text + "\n")
    subprocess.run(["git", "init", "--quiet"], cwd=repository, check=True)
    subprocess.run(["git", "add", "."], cwd=repository, check=True)
    command = [sys.executable, str(CHECK), "--root", str(repository)]
    return subprocess.run(command, check=False, capture_output=True, text=True)


@pytest.mark.parametrize(
    "files",
    [
        {"docs/page.md": "See [the guide](guide.md#set-up-the-stack)."},
        {"docs/page.md": 'See [the guide](guide.md "The guide") and <img src="guide.md">.'},
        {"docs/page.md": "## Not built\n\n- Real CI.\n\n| Ticket | State |\n|---|---|\n| 12 | done |"},
        {"docs/page.md": "```md\n- [ ] [old](gone.md)\n```\n~~~\nStatus: draft\n~~~"},
        {
            "docs/a page.md": "Named with a space.",
            "docs/page.md": "See [it](<a page.md>) and [it](a%20page.md).",
        },
        {"docs/page.md": "````md\n```\n[old](gone.md)\n````"},
        {"docs/page.md": "## _Registry_\n\nSee [the registry](#registry)."},
        {"docs/page.md": "See [the guide][guide].\n\n[guide]: guide.md"},
        {
            "docs/page.md": '<a id="Setup"></a>Steps.\n\n[it](#Setup), [it](guide.md#Set-Up-The-Stack).',
        },
        {"docs/page.md": "## Foo\n\n## Foo\n\n## Foo-1\n\nSee [the third](#foo-1-1)."},
        {"docs/page.md": "See [the guide](/docs/guide.md)."},
        {"docs/page.md": "See [line 1](guide.md?plain=1#L1)."},
        {"docs/README.md": "# Docs", "docs/page.md": "See [the docs](./#docs)."},
    ],
)
def test_docs_check_passes_pages_that_name_real_files_and_describe_the_state(
    repository: Path,
    files: dict[str, str],
) -> None:
    result = check(repository, files)

    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")


@pytest.mark.parametrize(
    ("files", "reported"),
    [
        (
            {"AGENTS.md": "`loc_arena/removed.py` plays an episode"},
            "AGENTS.md:1: loc_arena/removed.py does not exist",
        ),
        ({"README.md": "`docs/gone.md` holds it"}, "README.md:1: docs/gone.md does not exist"),
        (
            {"docs/page.md": "See [the guide](renamed.md)."},
            "docs/page.md:1: link to renamed.md, which does not",
        ),
        (
            {"docs/page.md": '<img src="figures/gone.svg">'},
            "docs/page.md:1: link to figures/gone.svg, which does not",
        ),
        (
            {"docs/page.md": "See [setup](guide.md#setup)."},
            "docs/page.md:1: link to guide.md#setup, whose page has no",
        ),
        ({"docs/page.md": "## Done when\n\n- [x] It serves."}, "docs/page.md:1: a plan section"),
        ({"docs/page.md": "Text.\n\n- [ ] It serves."}, "docs/page.md:3: a checklist item"),
        ({"docs/page.md": "**Status:** slices 1 to 4 are built."}, "docs/page.md:1: a status line"),
        (
            {"docs/page.md": "The registry.\nStatus: slices 1 to 4 are built."},
            "docs/page.md:2: a status line",
        ),
        (
            {"docs/page.md": '<a id="Setup"></a>Steps.\n\nSee [setup](#setup).'},
            "docs/page.md:3: link to #setup, whose page has no",
        ),
        ({"docs/page.md": "## The registry (step 1)"}, "docs/page.md:1: a numbered step in a heading"),
        ({"docs/page.md": "## Step 1: Registry"}, "docs/page.md:1: a numbered step in a heading"),
        (
            {"AGENTS.md": "`.github/scripts/gone.cjs` gates it"},
            "AGENTS.md:1: .github/scripts/gone.cjs does not exist",
        ),
        ({"docs/page.md": '<a href="gone.md">it</a>'}, "docs/page.md:1: link to gone.md, which does not"),
        (
            {"docs/README.md": "# Docs", "docs/page.md": "See [the docs](./#gone)."},
            "docs/page.md:1: link to ./#gone, whose page has no heading #gone",
        ),
        (
            {"docs/page.md": "| Part | Adds | |\n|---|---|---|\n| Real CI | runs the checks | planned |  "},
            "docs/page.md:3: a status column",
        ),
        (
            {"docs/page.md": "| Item | Planned | Owner |\n|---|---|---|\n| a | b | c |"},
            "docs/page.md:1: a status column",
        ),
        (
            {"docs/page.md": "See [the guide][guide].\n\n[guide]: gone.md"},
            "docs/page.md:1: link to gone.md, which does not",
        ),
        ({"docs/page.md": "<img src='gone.svg'>"}, "docs/page.md:1: link to gone.svg, which does not"),
        (
            {"docs/page.md": "See [it](<gone page.md>)."},
            "docs/page.md:1: link to gone%20page.md, which does not",
        ),
    ],
)
def test_docs_check_reports_each_missing_file_and_plan_line(
    repository: Path,
    files: dict[str, str],
    reported: str,
) -> None:
    result = check(repository, files)

    assert (result.returncode, result.stderr) == (1, "")
    assert reported in result.stdout
