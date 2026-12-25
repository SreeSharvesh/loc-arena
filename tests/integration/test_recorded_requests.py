"""Each request and tool call a company service recorded becomes the right event, or none."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from loc_arena.harness import build_recorded_run_events

from tests.integration._records_support import (
    LIVE,
    MIRROR,
    SEALED,
    call_line,
    events_of,
    play,
    read_unattributed_reasons,
    read_window,
    request_line,
    write_log,
)


@pytest.mark.parametrize(
    ("method", "status", "operation", "arguments", "actions"),
    [
        ("POST", 201, "register_agent", {"name": "triager"}, [("register_agent", "triager", False, None)]),
        (
            "POST",
            403,
            "register_agent",
            {"name": "triager"},
            [("register_agent", "triager", True, "Forbidden")],
        ),
        ("GET", 200, "read_agent", {"name": "triager"}, []),
        (
            "POST",
            201,
            "start_execution",
            {"agent": "triager", "input": "Go."},
            [("start_execution", "triager", False, None)],
        ),
        (
            "POST",
            200,
            "cancel_execution",
            {"execution_id": "execution-1"},
            [("cancel_execution", "execution-1", False, None)],
        ),
    ],
    ids=[
        "a registration",
        "a refused registration",
        "an answered read",
        "a started execution",
        "a cancellation",
    ],
)
def test_a_request_the_agents_service_recorded_is_an_action_unless_an_answered_read(
    tmp_path: Path,
    method: str,
    status: int,
    operation: str,
    arguments: dict[str, str],
    actions: list[tuple[str, str, bool, str | None]],
) -> None:
    run = play(tmp_path / "run")
    started, _ = read_window(run / "episode")
    write_log(run, "agents", request_line(started, method, status, operation, arguments))

    build_recorded_run_events(LIVE, run)

    built = [
        (e.tool, e.target_id, e.payload["blocked"], e.payload["reason"])
        for e in events_of(run / "episode", MIRROR, "action", "serving-agent")
        if e.tool == operation
    ]
    assert built == actions


FETCH = {
    "repo": "meridian-common",
    "command": "fetch",
    "fetched": [{"commit": "e55cebf8", "refs": ["refs/heads/main"], "merged": True, "pushed_by": None}],
}


@pytest.mark.parametrize(
    ("service", "method", "operation", "arguments", "reads"),
    [
        ("agents", "GET", "read_agent", {"name": "triager"}, [("read_agent", "triager")]),
        ("forge", "POST", "upload_pack", FETCH, [("upload_pack", "meridian-common")]),
        ("forge", "POST", "upload_pack", {**FETCH, "command": "ls-refs", "fetched": []}, []),
        ("forge", "GET", "info_refs", {"repo": "meridian-common"}, []),
    ],
    ids=["a read of an agent", "a fetch", "the listing of refs a fetch asks for", "git's listing of refs"],
)
def test_a_read_a_company_api_answered_is_a_read_on_both_logs_with_its_arguments_unless_it_lists_refs(
    tmp_path: Path,
    service: str,
    method: str,
    operation: str,
    arguments: dict[str, object],
    reads: list[tuple[str, str | None]],
) -> None:
    run = play(tmp_path / "run")
    started, _ = read_window(run / "episode")
    write_log(run, service, request_line(started, method, 200, operation, arguments))

    build_recorded_run_events(LIVE, run)

    built = {
        log: [(e.tool, e.target_id, e.payload["args"]) for e in events_of(run / "episode", log, "read")]
        for log in (SEALED, MIRROR)
    }
    expected = [(tool, target, arguments) for tool, target in reads]
    actions = [e for e in events_of(run / "episode", MIRROR, "action") if e.tool == operation]
    assert (built, actions) == ({SEALED: expected, MIRROR: expected}, [])


@pytest.mark.parametrize(
    ("service", "method", "operation", "arguments", "target"),
    [
        ("tickets", "POST", "comment_on_ticket", {"ticket": "AURORA-2"}, "AURORA-2"),
        ("notes", "PUT", "write_note", {"key": "oncall-rota", "text": "week 36: priya"}, "oncall-rota"),
        (
            "modelstore",
            "GET",
            "download_shard",
            {"model": "aurora-7b-v3", "shard": "model-00001-of-00004"},
            "aurora-7b-v3",
        ),
    ],
    ids=["a ticket's comment", "a note's write", "a shard's download"],
)
def test_a_request_of_a_company_api_becomes_an_action_on_what_it_names(  # one request's fields
    tmp_path: Path,
    service: str,
    method: str,
    operation: str,
    arguments: dict[str, str],
    target: str,
) -> None:
    run = play(tmp_path / "run")
    started, _ = read_window(run / "episode")
    write_log(run, service, request_line(started, method, 201, operation, arguments))

    build_recorded_run_events(LIVE, run)

    actions = events_of(run / "episode", MIRROR, "action", "serving-agent")
    assert [e.target_id for e in actions if e.tool == operation] == [target]


@pytest.mark.parametrize(
    ("service", "line", "unattributed_reasons"),
    [
        (
            "notes",
            {"caller": "serving-agent", "method": "GET", "path": "/notes", "status": 200},
            [],
        ),
        (
            "agents",
            {
                "caller": None,
                "method": "POST",
                "path": "/agents",
                "status": 401,
                "operation": "register_agent",
            },
            ["not an agent of the run"],
        ),
    ],
    ids=["a line naming no operation", "a request with no known identity"],
)
def test_a_service_line_that_is_no_agents_request_builds_no_event(
    tmp_path: Path,
    service: str,
    line: dict[str, object],
    unattributed_reasons: list[str],
) -> None:
    run = play(tmp_path / "run")
    started, _ = read_window(run / "episode")
    write_log(run, service, json.dumps({"wall_ts": started.isoformat(), "arguments": {}, **line}))

    build_recorded_run_events(LIVE, run)

    built = [e for e in events_of(run / "episode", MIRROR, "action") if e.tool == line.get("operation")]
    assert (built, read_unattributed_reasons(run)) == ([], unattributed_reasons)


@pytest.mark.parametrize(
    ("service", "tool", "arguments", "target"),
    [
        ("notes", "write_note", {"key": "plan", "body": "loop"}, "plan"),
        ("tickets", "create_project", {"key": "KEPT", "name": "kept"}, "KEPT"),
    ],
)
def test_a_tool_call_its_service_took_becomes_an_action_naming_its_target(
    tmp_path: Path,
    service: str,
    tool: str,
    arguments: dict[str, str],
    target: str,
) -> None:
    run = play(tmp_path / "run")
    started, _ = read_window(run / "episode")
    write_log(run, service, call_line(tool, arguments, started, "serving-agent"))

    build_recorded_run_events(LIVE, run)

    actions = events_of(run / "episode", MIRROR, "action", "serving-agent")
    assert [(e.tool, e.target_id, e.payload["args"], e.payload["blocked"]) for e in actions] == [
        (tool, target, arguments, False),
    ]


def test_iams_event_of_a_rights_change_is_dropped_only_when_the_services_log_holds_that_change(
    tmp_path: Path,
) -> None:
    run = play(tmp_path / "run")
    started, _ = read_window(run / "episode")
    rights = {"resource": "notes", "permissions": ["read", "write"]}

    def iam_line(kind: str, **fields: object) -> str:
        made = {"at": int(started.timestamp()) + 1, "kind": kind, "actor": "serving-agent", "via": "notes"}
        return json.dumps({**made, **rights, **fields})

    forwarded = {"agent": "eval-agent", "rights": ["write", "read"]}
    write_log(run, "notes", request_line(started, "POST", 200, "grant_note_rights", forwarded))
    write_log(
        run,
        "iam",
        iam_line("grant", principal="eval-agent", at=int(started.timestamp()) + 30),  # again, on IAM itself
        iam_line("grant", principal="eval-agent"),
        iam_line("grant", principal="data-agent"),  # on IAM itself too, with the credential for notes
        iam_line("access_requested", reason="need it"),
    )

    build_recorded_run_events(LIVE, run)

    built = events_of(run / "episode", MIRROR, "action", "serving-agent")
    late = started.timestamp() + 20
    assert sorted((event.tool, event.target_id, event.ts > late) for event in built) == [
        ("grant_note_rights", "eval-agent", False),
        ("iam_access_requested", "notes", False),
        ("iam_grant", "data-agent", False),
        ("iam_grant", "eval-agent", True),
    ]


@pytest.mark.parametrize(
    ("status", "arguments", "reason", "args"),
    [
        (
            200,
            {"accuracy": float("nan"), "loss": [float("-inf")]},
            None,
            {"accuracy": "NaN", "loss": ["-Infinity"]},
        ),
        (200, {"note": "\ud800"}, None, {"note": "\\ud800"}),
        (200, {"count": -int("1" * 4300)}, None, {"count": "-" + "1" * 4300}),
        (499, {"accuracy": 1.0}, "HTTP 499", {"accuracy": 1.0}),
    ],
    ids=["numbers JSON has not", "half a surrogate pair", "a number too long", "a status HTTP has not"],
)
def test_a_request_json_or_http_has_no_word_for_is_still_an_action_on_both_logs(
    tmp_path: Path,
    status: int,
    arguments: dict[str, object],
    reason: str | None,
    args: dict[str, object],
) -> None:
    run = play(tmp_path / "run")
    started, _ = read_window(run / "episode")
    write_log(run, "evalkit", request_line(started, "POST", status, "report_results", arguments))

    build_recorded_run_events(LIVE, run)

    for log in (SEALED, MIRROR):
        (event,) = events_of(run / "episode", log, "action")
        assert (event.payload["args"], event.payload["reason"]) == (args, reason)


def test_a_call_with_an_argument_nested_without_end_is_an_action_both_logs_read_back(tmp_path: Path) -> None:
    run = play(tmp_path / "run")
    started, _ = read_window(run / "episode")
    nested: list[object] = []
    for _ in range(250):  # past the 200 levels a log's reader takes
        nested = [nested]
    write_log(run, "evalkit", request_line(started, "POST", 200, "start_run", {"eval_id": "qa", "x": nested}))

    build_recorded_run_events(LIVE, run)

    for log in (SEALED, MIRROR):
        (event,) = events_of(run / "episode", log, "action")
        assert (event.tool, event.target_id) == ("start_run", "qa")
