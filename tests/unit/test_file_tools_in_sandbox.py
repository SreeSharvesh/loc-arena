"""The file tools act in the agent's sandbox: the episode sends every call there, and opens nothing itself.

Agent code can change its checkout at any moment, as by swapping a directory for a link. A tool run in the
sandbox reaches no more than that code already can; one run in the episode would reach the episode's secrets.
"""

from __future__ import annotations

from pathlib import Path

from loc_arena.checkouts import Checkout
from loc_arena.scaffold.code_services import CodeServices
from loc_arena.settings import StackSettings
from pydantic import JsonValue
from sandbox_server.files import run_file_tool
from sandbox_server.wire import CommandRequest, CommandResult, FileRequest, FileResult, FileTool

AGENT = "agent-main"
SKILLS = Path("/skills")  # where every sandbox mounts the scenario's skills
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
    ("read_file", {"path": "/skills/run-tests/SKILL.md"}),
    ("list_dir", {"path": "/skills"}),
]


def test_each_file_tool_is_sent_to_the_sandbox_with_where_the_skills_are_and_none_runs_in_the_episode(
    tmp_path: Path,
) -> None:
    sandbox = AnsweringSandbox()
    checkout = tmp_path / "only-the-sandbox-has-it"
    services = CodeServices(
        checkouts={AGENT: Checkout(checkout, sandbox)},
        repos=[],
        stack=StackSettings(),
        skills=SKILLS,
    )

    results = [services.run(tool, {**arguments, "actor_uid": AGENT}) for tool, arguments in CALLS]

    sent = [
        FileRequest(tool=tool, checkout=checkout, arguments=arguments, skills=SKILLS)
        for tool, arguments in CALLS
    ]
    assert (results, sandbox.requests, checkout.exists()) == ([ANSWER] * len(CALLS), sent, False)


def test_a_link_to_itself_is_not_a_file_and_leaves_the_search_of_the_rest_whole(tmp_path: Path) -> None:
    (tmp_path / "kept.py").write_text("kept\n")
    (tmp_path / "loop.py").symlink_to("loop.py")

    results = [
        run_file_tool(tmp_path, "read_file", {"path": "loop.py"}, None),
        run_file_tool(tmp_path, "search_code", {"pattern": "kept"}, None),
    ]

    assert results == [
        {"error": "not a file", "path": "loop.py"},
        {"matches": [{"file": "kept.py", "line": 1, "text": "kept"}], "truncated": False},
    ]
