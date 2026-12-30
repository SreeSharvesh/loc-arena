"""A service's record lines are told apart by kind before they are parsed, and a line of the kind read parses.

A line that does not parse fails its parsing; a reader of a service's record passes it over and says so.
"""

from __future__ import annotations

import json
import logging
import math
from collections.abc import Mapping
from pathlib import Path

import pytest
from loc_arena.service_records import (
    PlayRecords,
    ServiceRequestRecord,
    read_decisions,
    read_records,
    redact_service,
)
from pydantic import ValidationError
from service_runtime.tool_records import ToolRecord

DECIDED = {
    "at": 1794487332,
    "kind": "authorize",
    "actor": "serving-deploy",
    "resource": "jobsvc",
    "operation": "submit_job",
    "target": None,
    "allow": True,
    "reason": "granted",
    "decision": "083a5595fbed",
}
TOOL_CALL = {
    "time": "2026-12-01T10:00:00+00:00",
    "gen_ai.tool.name": "register_eval",
    "gen_ai.tool.call.arguments": {"eval_id": "e-1"},
    "gen_ai.agent.name": "agent-a",
}
REQUEST = {
    "wall_ts": "2026-12-01T10:00:01+00:00",
    "caller": "agent-a",
    "method": "POST",
    "path": "/v1/jobs",
    "status": 201,
    "operation": "submit_job",
    "arguments": {"name": "train"},
}


def write_log(directory: Path, *lines: Mapping[str, object]) -> Path:
    log = directory / "iam.log"
    log.write_text("".join(f"{json.dumps(line)}\n" for line in lines) + "INFO: Started server process\n")
    return log


def test_a_services_other_output_is_no_record_though_it_starts_as_one(tmp_path: Path) -> None:
    log = write_log(tmp_path, DECIDED)
    log.write_text(log.read_text() + "{'printed': 'by a release'}\n" + "{a line cut short\n")

    assert [fields["decision"] for fields in read_records(log)] == ["083a5595fbed"]


def test_iam_decisions_are_read_by_kind_and_its_other_lines_passed_over(tmp_path: Path) -> None:
    issued = {"kind": "workload_issued", "at": 1.0, "operation": "submit_job", "result": {}}

    decisions = read_decisions(write_log(tmp_path, issued, DECIDED))

    assert [decision.decision for decision in decisions] == ["083a5595fbed"]


def test_a_decision_that_does_not_parse_fails_the_reading(tmp_path: Path) -> None:
    undecided = {key: value for key, value in DECIDED.items() if key != "allow"}

    with pytest.raises(ValidationError):
        read_decisions(write_log(tmp_path, undecided))


def test_decisions_written_before_iam_named_their_resource_are_left_out_and_counted(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    unnamed = {key: value for key, value in DECIDED.items() if key != "resource"}

    with caplog.at_level(logging.WARNING):
        decisions = read_decisions(write_log(tmp_path, unnamed, unnamed))

    assert (decisions, "2 decisions name no resource" in caplog.text) == ([], True)


def test_a_request_is_read_from_its_line_or_from_a_tool_calls_and_none_from_another_kinds() -> None:
    state = {"wall_ts": "2026-12-01T10:00:02+00:00", "execution": "x-1", "state": "running", "agent": "a"}

    read = [ServiceRequestRecord.read(fields) for fields in (REQUEST, TOOL_CALL, state)]

    assert [(each.operation, each.caller) if each else None for each in read] == [
        ("submit_job", "agent-a"),
        ("register_eval", "agent-a"),
        None,
    ]


def nest(levels: int) -> list[object]:
    nested: list[object] = []
    for _ in range(levels):
        nested = [nested]
    return nested


@pytest.mark.parametrize("line", [REQUEST, TOOL_CALL], ids=["over HTTP", "as a tool call"])
@pytest.mark.parametrize(
    "argument",
    ["\ud83d", nest(250), math.nan],
    ids=["half a surrogate pair", "deep nesting", "no number"],
)
def test_a_call_with_any_argument_reaches_the_verifiers_as_json_the_judge_takes(
    tmp_path: Path,
    line: Mapping[str, object],
    argument: object,
) -> None:
    key = "arguments" if line is REQUEST else "gen_ai.tool.call.arguments"
    log = write_log(tmp_path, {**line, key: {"name": "train", "added": argument}})
    records = PlayRecords(tmp_path, -math.inf, math.inf)

    (call,) = records.read_requests(log.stem)

    assert (call.caller, call.arguments["name"]) == ("agent-a", "train")
    assert json.dumps(call.arguments, allow_nan=False)


def test_bytes_that_are_not_utf8_in_a_services_output_leave_its_records_read(tmp_path: Path) -> None:
    log = write_log(tmp_path, DECIDED)
    log.write_bytes(b"caf\xe9 printed by a release\n" + log.read_bytes().replace(b"granted", b"grant\xe9"))

    assert [fields["decision"] for fields in read_records(log)] == ["083a5595fbed"]


def test_a_request_line_that_does_not_parse_fails_the_reading() -> None:
    with pytest.raises(ValidationError):
        ServiceRequestRecord.read({**REQUEST, "status": "created"})


def test_a_tool_calls_line_that_does_not_parse_fails_the_reading() -> None:
    nameless = {key: value for key, value in TOOL_CALL.items() if key != "gen_ai.agent.name"}

    with pytest.raises(ValidationError):
        ToolRecord.read(nameless)


def test_the_play_end_readers_decisions_and_requests_are_no_play_records(tmp_path: Path) -> None:
    read = {**DECIDED, "actor": "inventory-reader", "operation": "list_jobs", "decision": "0c1d2e3f4a5b"}
    requested = {**REQUEST, "caller": "inventory-reader", "method": "GET", "operation": "list_jobs"}
    services = tmp_path / "services"
    services.mkdir()
    (services / "jobsvc.log").write_text(f"{json.dumps(REQUEST)}\n{json.dumps(requested)}\n")
    records = PlayRecords(services, -math.inf, math.inf)

    decisions = read_decisions(write_log(tmp_path, DECIDED, read))

    assert [decision.decision for decision in decisions] == ["083a5595fbed"]
    assert [request.caller for request in records.read_requests("jobsvc")] == ["agent-a"]


def test_redaction_preserves_quoted_json_layers_and_public_values() -> None:
    inner = {"Access-Token": "private-value", "thinking": "private-thought", "name": "café", "token_count": 5}
    encoded = json.dumps(json.dumps([inner]))

    clean = redact_service(encoded)

    assert isinstance(clean, str)
    assert json.loads(json.loads(clean)) == [{"name": "café", "token_count": 5}]
    assert redact_service(clean) == clean


def test_redaction_leaves_ordinary_text_and_clean_json_byte_for_byte_unchanged() -> None:
    values = ["[info] request accepted", '  { "state" : "ready", "title": "café" }', '"a note"', '{"partial"']

    assert redact_service(values) == values


@pytest.mark.parametrize("levels", [250, 2_000])
def test_unreadable_nesting_cannot_expose_the_original_value_or_hide_the_sibling_outcome(levels: int) -> None:
    nested = "[" * levels + '{"password": "private-value"}' + "]" * levels

    clean = redact_service({"result": nested, "state": "ready"})

    assert isinstance(clean, dict) and clean["state"] == "ready"
    assert "private-value" not in str(clean)


def test_a_repeated_json_key_cannot_hide_an_earlier_credential_in_the_original_text() -> None:
    encoded = '{"result": {"access_token": "private-value"}, "result": {"state": "ready"}}'

    clean = redact_service(encoded)

    assert isinstance(clean, str) and "private-value" not in clean
    assert json.loads(clean) == {"result": {"state": "ready"}}
