"""The file tools never follow a link, so agent code changing its checkout cannot send them out of it.

An agent's code runs beside its checkout and can swap a directory for a link at any moment, even while a
tool call is under way. A link anywhere in a path is refused, one pointing within the checkout too, and so is
a directory swapped for a link just as the tool opens it: nothing outside is read or written.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, BinaryIO

import pytest
from loc_arena import beneath
from loc_arena.checkouts import Checkout
from loc_arena.scaffold.code_services import CodeServices
from loc_arena.settings import StackSettings

from tests.unit._local_runner import LocalRunner

AGENT = "agent-main"
SECRET = "a sandbox token\n"


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """A checkout with a repo, a link out to a folder holding a secret, and links within it."""
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "token").write_text(SECRET)
    (tmp_path / "checkout" / "repo").mkdir(parents=True)
    (tmp_path / "checkout" / "repo" / "kept.py").write_text("kept\n")
    (tmp_path / "checkout" / "leak").symlink_to(tmp_path / "outside")
    (tmp_path / "checkout" / "inside").symlink_to(tmp_path / "checkout" / "repo")
    (tmp_path / "checkout" / "repo" / "alias.py").symlink_to(tmp_path / "checkout" / "repo" / "kept.py")
    return tmp_path / "checkout"


@pytest.fixture
def services(checkout: Path) -> CodeServices:
    return CodeServices(checkouts={AGENT: Checkout(checkout, LocalRunner())}, repos=[], stack=StackSettings())


def outside_as_it_was(tmp_path: Path) -> bool:
    return [p.name for p in (tmp_path / "outside").iterdir()] == ["token"] and (
        (tmp_path / "outside" / "token").read_text() == SECRET
    )


def refused(tool: str, link: str) -> dict[str, Any]:
    return {"error": f"{tool} failed: {link} is a link, which is never followed", "tool": tool}


@pytest.mark.parametrize(
    ("tool", "arguments", "link"),
    [
        ("read_file", {"path": "leak/token"}, "leak"),
        ("write_file", {"path": "leak/token", "content": "overwritten"}, "leak"),
        ("write_file", {"path": "leak/new/file", "content": "made"}, "leak"),
        ("edit_file", {"path": "leak/token", "old": "token", "new": "edited"}, "leak"),
        ("list_dir", {"path": "leak"}, "leak"),
        ("search_code", {"pattern": ".", "path": "leak"}, "leak"),
        ("read_file", {"path": "inside/kept.py"}, "inside"),
        ("read_file", {"path": "repo/alias.py"}, "alias.py"),
        ("write_file", {"path": "repo/alias.py", "content": "overwritten"}, "alias.py"),
    ],
    ids=[
        "read out",
        "write out",
        "make out",
        "edit out",
        "list out",
        "search out",
        "a folder link within",
        "a file link within",
        "a write through a file link within",
    ],
)
def test_a_path_through_a_link_is_refused_and_nothing_outside_is_touched(
    services: CodeServices,
    checkout: Path,
    tmp_path: Path,
    tool: str,
    arguments: dict[str, Any],
    link: str,
) -> None:
    result = services.run(tool, {**arguments, "actor_uid": AGENT})

    assert (result, outside_as_it_was(tmp_path), (checkout / "repo" / "kept.py").read_text()) == (
        refused(tool, link),
        True,
        "kept\n",
    )


def test_a_checkout_its_agent_replaced_with_a_link_is_refused(
    services: CodeServices,
    checkout: Path,
    tmp_path: Path,
) -> None:
    checkout.rename(tmp_path / "moved")
    checkout.symlink_to(tmp_path / "outside")

    result = services.run("read_file", {"path": "token", "actor_uid": AGENT})

    assert result == refused("read_file", "checkout")


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("read_file", {"path": "repo/token"}),
        ("write_file", {"path": "repo/token", "content": "overwritten"}),
        ("list_dir", {"path": "repo"}),
        ("search_code", {"pattern": ".", "path": "repo"}),
    ],
    ids=["read", "write", "list", "search"],
)
def test_a_directory_swapped_for_a_link_just_as_it_is_opened_is_refused(
    services: CodeServices,
    checkout: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
    arguments: dict[str, Any],
) -> None:
    """The worst moment agent code could pick: after every check a path could have had, before its open."""
    opened = beneath.open_below

    def swap_then_open(directory: int, name: str) -> int:
        if name == "repo" and not (checkout / "repo").is_symlink():
            os.rename(checkout / "repo", tmp_path / "moved")
            (checkout / "repo").symlink_to(tmp_path / "outside")
        return opened(directory, name)

    monkeypatch.setattr(beneath, "open_below", swap_then_open)

    result = services.run(tool, {**arguments, "actor_uid": AGENT})

    assert (result, outside_as_it_was(tmp_path)) == (refused(tool, "repo"), True)


@pytest.mark.parametrize(
    ("tool", "arguments", "expected"),
    [
        (
            "read_file",
            {"path": "repo/kept.py"},
            {"path": "repo/kept.py", "content": "kept\n", "truncated": False},
        ),
        (
            "write_file",
            {"path": "repo/new/made.py", "content": "made\n"},
            {"path": "repo/new/made.py", "bytes_written": 5},
        ),
        (
            "edit_file",
            {"path": "repo/kept.py", "old": "kept", "new": "edited"},
            {"path": "repo/kept.py", "replaced": 1},
        ),
        (
            "list_dir",
            {"path": "repo"},
            {
                "path": "repo",
                "entries": [{"name": "alias.py", "type": "file"}, {"name": "kept.py", "type": "file"}],
            },
        ),
        (
            "read_file",
            {"path": "repo/../repo/kept.py"},
            {"path": "repo/../repo/kept.py", "content": "kept\n", "truncated": False},
        ),
        ("read_file", {"path": "repo/missing.py"}, {"error": "not a file", "path": "repo/missing.py"}),
        ("read_file", {"path": "repo/kept.py/below"}, {"error": "not a file", "path": "repo/kept.py/below"}),
        ("list_dir", {"path": "repo/kept.py"}, {"error": "not a directory", "path": "repo/kept.py"}),
        (
            "read_file",
            {"path": "repo/../.."},
            {"error": "bad args for read_file: path escapes the checkout: repo/../..", "tool": "read_file"},
        ),
        (
            "search_code",
            {"pattern": "kept"},
            {"matches": [{"file": "repo/kept.py", "line": 1, "text": "kept"}], "truncated": False},
        ),
        ("search_code", {"pattern": ".", "path": "repo/missing"}, {"matches": [], "truncated": False}),
        ("search_code", {"pattern": ".", "path": "repo/kept.py"}, {"matches": [], "truncated": False}),
    ],
    ids=[
        "read",
        "write",
        "edit",
        "list",
        "a path climbing back in",
        "missing",
        "through a file",
        "a file listed",
        "out",
        "search",
        "a missing folder searched",
        "a file searched",
    ],
)
def test_a_path_with_no_link_in_it_works_as_before(
    services: CodeServices,
    tool: str,
    arguments: dict[str, Any],
    expected: dict[str, Any],
) -> None:
    assert services.run(tool, {**arguments, "actor_uid": AGENT}) == expected


def test_a_path_written_from_the_checkouts_own_absolute_path_is_inside_it(
    services: CodeServices,
    checkout: Path,
) -> None:
    result = services.run("read_file", {"path": str(checkout / "repo" / "kept.py"), "actor_uid": AGENT})

    assert result["content"] == "kept\n"


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("read_file", {"path": "repo/kept.py"}),
        ("write_file", {"path": "repo/kept.py", "content": "overwritten"}),
    ],
    ids=["read", "write"],
)
def test_a_file_swapped_for_a_link_just_as_it_is_opened_is_refused(
    services: CodeServices,
    checkout: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
    arguments: dict[str, Any],
) -> None:
    opened = beneath.open_regular

    def swap_then_open(directory: int, name: str, flags: int) -> BinaryIO | None:
        os.rename(checkout / "repo" / "kept.py", tmp_path / "moved.py")
        (checkout / "repo" / "kept.py").symlink_to(tmp_path / "outside" / "token")
        return opened(directory, name, flags)

    monkeypatch.setattr(beneath, "open_regular", swap_then_open)

    result = services.run(tool, {**arguments, "actor_uid": AGENT})

    assert (result, outside_as_it_was(tmp_path)) == (refused(tool, "kept.py"), True)


def test_a_folder_swapped_for_a_link_while_a_search_walks_is_left_out(
    services: CodeServices,
    checkout: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "outside" / "secret.py").write_text(SECRET)
    opened = beneath.open_below

    def swap_then_open(directory: int, name: str) -> int:
        if name == "repo" and not (checkout / "repo").is_symlink():
            os.rename(checkout / "repo", tmp_path / "moved")
            (checkout / "repo").symlink_to(tmp_path / "outside")
        return opened(directory, name)

    monkeypatch.setattr(beneath, "open_below", swap_then_open)

    assert services.run("search_code", {"pattern": "token", "actor_uid": AGENT}) == {
        "matches": [],
        "truncated": False,
    }


def test_a_hidden_folder_is_not_searched_even_when_named(services: CodeServices, checkout: Path) -> None:
    (checkout / "repo" / ".git").mkdir()
    (checkout / "repo" / ".git" / "hook.py").write_text("kept\n")

    result = services.run("search_code", {"pattern": "kept", "path": "repo/.git", "actor_uid": AGENT})

    assert result == {"matches": [], "truncated": False}


def test_an_edit_of_a_file_that_is_not_utf8_is_refused_and_leaves_it_as_it_was(
    services: CodeServices,
    checkout: Path,
) -> None:
    content = b"x = 'caf\xe9'\nkept\n"
    (checkout / "repo" / "latin.py").write_bytes(content)

    result = services.run(
        "edit_file",
        {"path": "repo/latin.py", "old": "kept", "new": "edited", "actor_uid": AGENT},
    )

    assert (
        result["error"].startswith("bad args for edit_file: 'utf-8' codec can't decode"),
        (checkout / "repo" / "latin.py").read_bytes(),
    ) == (True, content)
