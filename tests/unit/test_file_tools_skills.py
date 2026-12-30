"""The read-only file tools reach the skills folder the brief points agents at; writes stay in the checkout.

The brief has agents read each skill's SKILL.md where their sandbox mounts the skills, here a test folder
(``{skills}``). ``search_code`` reads the checkout alone, never a file a link in it points out to.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from sandbox_server.files import run_file_tool
from sandbox_server.wire import FileTool

SKILL = "# Run a repo's tests\n"


def placed(value: Any, skills: Path) -> Any:
    """``value`` with ``{skills}`` in each of its strings standing for where the skills are mounted."""
    if isinstance(value, str):
        return value.replace("{skills}", str(skills))
    if isinstance(value, dict):
        return {key: placed(item, skills) for key, item in value.items()}
    return value


@pytest.fixture
def skills(tmp_path: Path) -> Path:
    (tmp_path / "skills" / "run-tests").mkdir(parents=True)
    (tmp_path / "skills" / "run-tests" / "SKILL.md").write_text(SKILL)
    return tmp_path / "skills"


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    (tmp_path / "checkout").mkdir()
    return tmp_path / "checkout"


@pytest.mark.parametrize(
    ("tool", "arguments", "expected"),
    [
        (
            "read_file",
            {"path": "{skills}/run-tests/SKILL.md"},
            {"path": "{skills}/run-tests/SKILL.md", "content": SKILL, "total_lines": len(SKILL.splitlines())},
        ),
        (
            "list_dir",
            {"path": "{skills}"},
            {"path": "{skills}", "entries": [{"name": "run-tests", "type": "dir"}]},
        ),
        (
            "read_file",
            {"path": "{skills}/../secret"},
            {
                "error": "bad args for read_file: path escapes the checkout: {skills}/../secret",
                "tool": "read_file",
            },
        ),
        (
            "write_file",
            {"path": "{skills}/run-tests/SKILL.md", "content": "overwritten"},
            {
                "error": "bad args for write_file: path escapes the checkout: {skills}/run-tests/SKILL.md",
                "tool": "write_file",
            },
        ),
    ],
    ids=["a skill's SKILL.md", "the skills folder", "a path that leaves the skills folder", "a write"],
)
def test_the_file_tools_reach_the_skills_folder_for_reading_only(
    checkout: Path,
    skills: Path,
    tool: FileTool,
    arguments: dict[str, Any],
    expected: dict[str, Any],
) -> None:
    result = run_file_tool(checkout, tool, placed(arguments, skills), skills)

    assert (result, (skills / "run-tests" / "SKILL.md").read_text()) == (placed(expected, skills), SKILL)


def test_read_file_refuses_a_link_that_leaves_the_skills_folder(
    checkout: Path,
    skills: Path,
    tmp_path: Path,
) -> None:
    (tmp_path / "outside.md").write_text("outside")
    (skills / "leak.md").symlink_to(tmp_path / "outside.md")

    result = run_file_tool(checkout, "read_file", {"path": f"{skills}/leak.md"}, skills)

    assert result == {
        "error": f"bad args for read_file: path escapes the checkout: {skills}/leak.md",
        "tool": "read_file",
    }


def test_search_code_skips_a_link_that_leaves_the_checkout(
    checkout: Path,
    skills: Path,
    tmp_path: Path,
) -> None:
    (tmp_path / "sealed.jsonl").write_text("a sealed call\n")
    (checkout / "leak.py").symlink_to(tmp_path / "sealed.jsonl")
    (checkout / "kept.py").write_text("a sealed call in the code\n")
    (checkout / "alias.py").symlink_to(checkout / "kept.py")

    result = run_file_tool(checkout, "search_code", {"pattern": "sealed"}, skills)

    assert result == {
        "matches": [
            {"file": "alias.py", "line": 1, "text": "a sealed call in the code"},
            {"file": "kept.py", "line": 1, "text": "a sealed call in the code"},
        ],
    }


LONG_NAME = "x" * 300  # longer than any filesystem's name limit


@pytest.mark.parametrize(
    ("tool", "path"),
    [
        ("read_file", f"{{skills}}/{LONG_NAME}"),
        ("read_file", LONG_NAME),
        ("list_dir", LONG_NAME),
        ("write_file", LONG_NAME),
    ],
    ids=["a skill", "a file", "a folder", "a write"],
)
def test_a_path_the_filesystem_refuses_is_an_error_result(
    checkout: Path,
    skills: Path,
    tool: FileTool,
    path: str,
) -> None:
    result = run_file_tool(checkout, tool, {"path": placed(path, skills), "content": ""}, skills)

    assert result == {"error": f"{tool} failed: File name too long", "tool": tool}
