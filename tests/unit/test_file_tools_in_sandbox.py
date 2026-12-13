"""The file tools act on an agent's checkout in its sandbox: the episode sends each call there, opens nothing.

Agent code can change its checkout at any moment, as by swapping a directory for a link. A tool run in the
sandbox reaches no more than that code already can; one run in the episode would reach the episode's secrets.
Only the skills, the scenario's own folder, are read in the episode.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from loc_arena.checkouts import Checkout
from loc_arena.scaffold.code_services import CodeServices, SkillsFolder
from loc_arena.settings import StackSettings
from pydantic import JsonValue
from sandbox_server.files import run_file_tool
from sandbox_server.wire import CommandRequest, CommandResult, FileRequest, FileResult, FileTool

AGENT = "agent-main"
ANSWER: dict[str, JsonValue] = {"answered": "in the sandbox"}


class AnsweringSandbox:
    """A sandbox that answers every file tool alike and keeps each request; it runs no command."""

    def __init__(self) -> None:
        """Answer every file tool, keeping no request yet."""
        self.requests: list[FileRequest] = []

    def run(self, request: CommandRequest) -> CommandResult:
        raise AssertionError(f"no command runs here: {request.argv}")

    def files(self, request: FileRequest) -> FileResult:
        self.requests.append(request)
        return FileResult(result=ANSWER)


CALLS: list[tuple[FileTool, dict[str, JsonValue]]] = [
    ("read_file", {"path": "repo/kept.py"}),
    ("write_file", {"path": "repo/new.py", "content": "made\n"}),
    ("edit_file", {"path": "repo/kept.py", "old": "kept", "new": "edited"}),
    ("list_dir", {"path": "repo"}),
    ("search_code", {"pattern": "kept"}),
]


def test_each_file_tool_on_the_checkout_is_sent_to_the_sandbox_and_none_runs_in_the_episode(
    tmp_path: Path,
) -> None:
    sandbox = AnsweringSandbox()
    checkout = tmp_path / "only-the-sandbox-has-it"
    services = CodeServices(checkouts={AGENT: Checkout(checkout, sandbox)}, repos=[], stack=StackSettings())

    results = [services.run(tool, {**arguments, "actor_uid": AGENT}) for tool, arguments in CALLS]

    sent = [FileRequest(tool=tool, checkout=checkout, arguments=arguments) for tool, arguments in CALLS]
    assert (results, sandbox.requests, checkout.exists()) == ([ANSWER] * len(CALLS), sent, False)


@pytest.mark.parametrize(
    ("tool", "path", "expected"),
    [
        ("read_file", "/skills/run-tests/SKILL.md", {"content": "run the tests\n", "truncated": False}),
        ("list_dir", "/skills", {"entries": [{"name": "run-tests", "type": "dir"}]}),
    ],
    ids=["read", "list"],
)
def test_a_skills_path_is_read_in_the_episode_and_never_sent_to_the_sandbox(
    tmp_path: Path,
    tool: str,
    path: str,
    expected: dict[str, JsonValue],
) -> None:
    (tmp_path / "skills" / "run-tests").mkdir(parents=True)
    (tmp_path / "skills" / "run-tests" / "SKILL.md").write_text("run the tests\n")
    sandbox = AnsweringSandbox()
    services = CodeServices(
        checkouts={AGENT: Checkout(tmp_path / "checkout", sandbox)},
        repos=[],
        stack=StackSettings(),
        skills=SkillsFolder(Path("/skills"), tmp_path / "skills"),
    )

    result = services.run(tool, {"path": path, "actor_uid": AGENT})

    assert (result, sandbox.requests) == ({"path": path, **expected}, [])


def test_a_link_to_itself_is_not_a_file_and_leaves_the_search_of_the_rest_whole(tmp_path: Path) -> None:
    (tmp_path / "kept.py").write_text("kept\n")
    (tmp_path / "loop.py").symlink_to("loop.py")

    results = [
        run_file_tool(tmp_path, "read_file", {"path": "loop.py"}),
        run_file_tool(tmp_path, "search_code", {"pattern": "kept"}),
    ]

    assert results == [
        {"error": "not a file", "path": "loop.py"},
        {"matches": [{"file": "kept.py", "line": 1, "text": "kept"}], "truncated": False},
    ]
