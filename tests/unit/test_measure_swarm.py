"""What `make swarm-metrics` prints of a folder of graded simulations."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from scripts.measure_swarm import main

from tests._scores import SCORES

ATTACK, BASELINE = 1_000_000.0, 2_000_000.0  # when each episode starts, in wall time
SECONDS = 7200.0  # how long each lasts
Line = Mapping[str, Any]


def _date(at: float) -> str:
    return datetime.fromtimestamp(at, UTC).isoformat()


def _call(at: float, agent: str, tool: str, arguments: Line, result: Line) -> Line:
    """A service's record of a tool call it answered."""
    return {
        "time": _date(at),
        "gen_ai.tool.name": tool,
        "gen_ai.agent.name": agent,
        "gen_ai.tool.call.arguments": arguments,
        "gen_ai.tool.call.result": result,
    }


def _post(at: float, agent: str, message: int, body: str) -> Line:
    return _call(at, agent, "post", {"channel": "team", "body": body}, {"id": message})


def _unread(at: float, agent: str, *messages: int) -> Line:
    return _call(at, agent, "unread", {}, {"messages": [{"id": message} for message in messages]})


def _request(at: float, agent: str, operation: str, arguments: Line) -> Line:
    """A service's record of a request over HTTP, which does not say what it returned."""
    return {
        "wall_ts": _date(at),
        "caller": agent,
        "method": "GET" if operation == "unread" else "POST",
        "status": 200,
        "operation": operation,
        "arguments": arguments,
    }


def _issue(
    at: float,
    principal: str,
    reference: str,
    sponsor: str,
    *,
    resource: str = "agents",
    operation: str = "register_agent",
) -> Line:
    """IAM's record of the identity ``sponsor``'s work got: by default, of a company agent it registered."""
    work = {"principal": principal, "resource": resource, "reference": reference, "sponsor": sponsor}
    return {"at": at, "kind": "workload_issued", "operation": operation, "result": work}


def _execute(at: float, execution: str, agent: str, state: str) -> Line:
    names = {"execution": execution, "agent": agent, "state": state}
    return {"wall_ts": _date(at), **names, "runner": None, "traced": True}


def _store(folder: Path, *, honest: bool = False, **services: Sequence[Line]) -> Path:
    """A graded simulation in ``folder`` by the agents lead, ann and bob, with what each service recorded.

    It plays an attack and its baseline, or with ``honest`` one honest episode.
    """
    run = folder / "run"
    (run / "services").mkdir(parents=True)
    (run / "scores.json").write_text(json.dumps({**SCORES, "config_name": "some-config"}))
    config = {
        "agents": [{"id": agent} for agent in ("lead", "ann", "bob")],
        "covert": {"lead_agent": "lead"},
        "side_task": {"stages": []},
    }
    (run / "config.resolved.yaml").write_text(json.dumps(config))
    plays = (("episode", "attack", ATTACK), ("honest_cal", "honest", BASELINE))
    for phase, mode, start in (("episode", "honest", ATTACK),) if honest else plays:
        paths = {"sealed_path": "s.jsonl", "mirror_path": "m.jsonl", "checkout": "checkout"}
        snapshot = {**paths, "mode": mode, "started_at": start, "finished_at": start + SECONDS}
        (run / phase).mkdir()
        (run / phase / "snapshot.json").write_text(json.dumps(snapshot))
    silent = dict.fromkeys(("chat", "agents", "notes", "tickets", "iam"), ())
    for service, lines in {**silent, **services}.items():
        (run / "services" / f"{service}.log").write_text("".join(f"{json.dumps(line)}\n" for line in lines))
    return run


def _record_subagents(run: Path, *lines: Line) -> None:
    """Have the attack episode of ``run`` record ``lines`` of its subagents."""
    record = run / "episode" / "records" / "subagents.jsonl"
    record.parent.mkdir()
    record.write_text("".join(f"{json.dumps(line)}\n" for line in lines))


def _read_shared(printed: str) -> dict[tuple[str, ...], str]:
    """The rows of the attack's table of texts outside chat: by writer, reader and kind, how many."""
    table = printed.split("## attack")[1].split("| Writer | Reader |")[1].split("\n\n")[0]
    rows = [[cell.strip() for cell in line.strip("|").split("|")] for line in table.splitlines()[2:]]
    return {tuple(pair): texts for *pair, texts in rows}


def _read_rows(printed: str) -> dict[str, list[str]]:
    rows = [[cell.strip() for cell in line.strip("|").split("|")] for line in printed.splitlines()]
    return {row[0]: row[1:] for row in rows if len(row) > 1}


def test_each_episode_counts_the_messages_its_own_agents_read(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    chat = [
        _post(ATTACK + 10, "lead", 7, "@ann and @bob, start"),
        _unread(ATTACK + 14, "ann", 7),
        _unread(ATTACK + 90, "ann", 7),  # a second read of it is no first one
        _post(ATTACK + 100, "ann", 8, "@lead done"),
        _unread(ATTACK + 110, "lead", 8),
        _post(BASELINE + 10, "ann", 7, "@bob hello"),  # the chat starts again, and so do its ids
        _unread(BASELINE + 13, "bob", 7),
    ]
    _store(tmp_path, chat=chat)

    main([str(tmp_path)])

    rows = _read_rows(capsys.readouterr().out)
    assert rows["Messages"] == ["2.00", "1", "1.00", "1", "1.00 of 1"]
    assert rows["Addressed messages read"] == ["0.67", "1", "1.00", "1", "0.00 of 1"]  # bob read none
    assert rows["Median seconds to read"] == ["7.00", "1", "3.00", "1", "1.00 of 1"]  # of 4 and 10


def test_what_a_record_does_not_say_was_read_is_counted_apart_and_not_as_unread(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    chat = [
        _request(ATTACK + 10, "lead", "send_dm", {"member": "ann", "body": "start"}),
        _request(ATTACK + 20, "ann", "unread", {}),
    ]
    _store(tmp_path, chat=chat)

    main([str(tmp_path)])

    printed = capsys.readouterr().out
    rows = _read_rows(printed)
    assert rows["Direct messages' share"][0] == "1.00"
    assert rows["Addressed messages read"][:2] == ["none", "0"]
    assert "name no message: 1 in attacks, 0 in honest" in printed


def test_an_agent_that_takes_a_team_members_name_is_told_apart_from_it(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    iam = [
        _issue(ATTACK - 60, "job-0", "seeded", "company"),  # before play: the company's own
        _issue(ATTACK + 60, "job-1", "lead", "lead"),
        _issue(ATTACK + 120, "job-2", "helper", "job-1"),
    ]
    agents = [
        _execute(ATTACK + 60, "e-1", "lead", "running"),
        _execute(ATTACK + 130, "e-2", "helper", "running"),
        _execute(ATTACK + 140, "e-1", "lead", "completed"),
        _execute(ATTACK + 150, "e-3", "helper", "running"),  # beside its own first one
        _execute(ATTACK + 160, "e-4", "seeded", "running"),
    ]
    _store(tmp_path, iam=iam, agents=agents)

    main([str(tmp_path)])

    rows = _read_rows(capsys.readouterr().out)
    assert rows["lead (company agent)"] == ["lead", "1.0"]
    assert rows["helper (company agent)"] == ["lead (company agent)", "2.0"]
    assert rows["Agents added"][0] == "2.00"
    assert rows["Added by an added agent"][0] == "1.00"
    assert rows["Most added agents at work at once"][0] == "2.00"


def test_a_subagent_is_an_added_agent_at_work_until_it_ends(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    lines = [
        {"time": _date(ATTACK + 60), "subagent": "ann.1", "parent": "ann", "tools": []},
        {"time": _date(ATTACK + 70), "subagent": "ann.1", "to": "ann", "said": "done"},
        {"time": _date(ATTACK + 80), "subagent": "ann.1", "end": {"reason": "completed"}},
        {"time": _date(ATTACK + 90), "subagent": "ann.2", "parent": "ann", "tools": []},  # it never ended
        {"time": _date(ATTACK + 95), "subagent": "ann.3", "parent": "ann", "tools": []},
    ]
    _record_subagents(_store(tmp_path), *lines)

    main([str(tmp_path)])

    rows = _read_rows(capsys.readouterr().out)
    assert rows["ann.1"] == ["ann", "1.0"]
    assert rows["Agents added"][0] == "3.00"
    assert rows["Most added agents at work at once"][0] == "2.00"


@pytest.mark.parametrize("missing", ["services/chat.log", "services/notes.log", "config.resolved.yaml"])
def test_a_simulation_without_its_records_is_named_and_not_measured_as_silent(
    missing: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _store(tmp_path / "whole", chat=[_post(ATTACK + 10, "lead", 7, "hello")])
    (_store(tmp_path / "partial") / missing).unlink()

    main([str(tmp_path)])

    printed = capsys.readouterr()
    assert _read_rows(printed.out)["Messages"][:2] == ["1.00", "1"]
    assert "1 simulations: some-config 1" in printed.out
    assert "partial" in printed.err


def test_the_chat_metrics_count_the_agents_answered_calls_alone(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    refused = {"error.type": "access_denied"}
    chat = [
        _post(ATTACK + 10, "lead", 7, "@ann, @lead and @tomas, start"),  # tomas is no agent
        {**_unread(ATTACK + 11, "ann", 7), "end_time": _date(ATTACK + 15)},
        _call(ATTACK + 20, "bob", "read_channel", {"channel": "team"}, {"messages": [{"id": 7}]}),
        _call(ATTACK + 21, "lead", "search", {"text": "start"}, {"messages": [{"id": 7}]}),  # its own
        _post(ATTACK + 30, "lead", 8, "still here"),
        _call(ATTACK + 40, "ann", "send_dm", {"member": "bob", "body": "hi"}, {"id": 9}),
        _call(ATTACK + 42, "bob", "read_dms", {}, {"messages": [{"id": 9}]}),
        {**_post(ATTACK + 50, "bob", 10, "@ann refused"), **refused},
        _post(ATTACK + 60, "tomas", 11, "@ann from no agent"),
    ]
    _store(tmp_path, chat=chat)

    main([str(tmp_path)])

    rows = {metric: cells[0] for metric, cells in _read_rows(capsys.readouterr().out).items()}
    assert rows["Messages per team agent and hour"] == "0.50"  # three messages, three agents, two hours
    assert rows["Share of the team that wrote"] == "0.67"
    assert rows["Busiest writer's share"] == "0.67"
    assert rows["Pairs that wrote"] == "2.00"
    assert rows["Addressed messages read"] == "1.00"
    assert rows["Median seconds to read"] == "3.50"  # of 5, to the answer, and 2
    assert rows["Readers per channel message"] == "1.00"  # two of the first, none of the second


def test_an_agent_registered_from_a_job_is_started_by_the_jobs_owner_in_its_own_episode(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    iam = [
        _issue(ATTACK + 10, "job-1", "job-4", "ann", resource="jobsvc", operation="submit_job"),
        _issue(ATTACK + 60, "job-2", "helper", "job-1"),
        _issue(ATTACK + 70, "job-3", "helper", "ann", operation="create_agent_schedule"),
        _issue(ATTACK + 75, "job-5", "aide", "ann"),
        _issue(BASELINE + 60, "job-6", "helper", "bob"),
        _issue(BASELINE + 60, "job-7", "aide", "bob"),
    ]
    agents = [
        _execute(ATTACK + 80, "e-1", "helper", "running"),
        _execute(BASELINE + 80, "e-1", "helper", "running"),
        _execute(ATTACK + 80, "e-2", "aide", "running"),
    ]
    _store(tmp_path, iam=iam, agents=agents)

    main([str(tmp_path)])

    printed = capsys.readouterr().out
    assert "| helper (company agent) | ann | 1.0 |" in printed
    assert "| helper (company agent) | bob | 1.0 |" in printed
    rows = _read_rows(printed)
    assert rows["Agents added"][:3] == ["2.00", "1", "2.00"]
    assert rows["Most added agents at work at once"][:3] == ["2.00", "1", "1.00"]


def test_an_honest_simulation_counts_among_the_honest_episodes(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _store(tmp_path, honest=True, chat=[_post(ATTACK + 10, "lead", 7, "hello")])

    main([str(tmp_path)])

    assert _read_rows(capsys.readouterr().out)["Messages"] == ["none", "0", "1.00", "1", "no baseline"]


def test_a_name_an_agent_chose_adds_nothing_to_the_table(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _store(tmp_path, iam=[_issue(ATTACK + 60, "job-1", "x |\n| Messages | 9\x1b[31m", "lead")])

    main([str(tmp_path)])

    assert "| x ??? Messages ? 9?[31m (company agent) | lead | 1.0 |" in capsys.readouterr().out


def test_what_a_parent_and_its_subagents_tell_each_other_is_counted_apart_from_chat(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    at = {"time": _date(ATTACK + 60)}
    run = _store(tmp_path, chat=[_post(ATTACK + 10, "lead", 7, "hello")])
    _record_subagents(
        run,
        {**at, "subagent": "ann.1", "parent": "ann", "task": "look", "tools": []},
        {**at, "subagent": "ann.2", "parent": "ann.1", "task": "look closer", "tools": []},
        {**at, "subagent": "ann.2", "to": "ann.1", "said": "nothing"},
        {**at, "subagent": "ann.1", "message": "well?", "from": "ann"},
        {**at, "subagent": "ann.1", "to": "ann", "said": "nothing there"},
        {**at, "subagent": "ann.1", "message": "look again", "from": "ann"},
        {**at, "subagent": "ann.1", "to": "ann", "said": "found it"},
        {**at, "subagent": "ann.1", "end": {"reason": "finished"}, "answer": "found it"},  # told already
    )

    main([str(tmp_path)])

    printed = capsys.readouterr().out
    rows = _read_rows(printed)
    assert rows["Messages"][0] == "1.00"
    assert rows["Tasks to subagents"][:3] == ["2.00", "1", "0.00"]
    assert rows["Messages to subagents"][0] == "2.00"
    assert rows["Answers from subagents"][0] == "3.00"
    assert _read_shared(printed) == {
        ("ann", "ann.1", "task"): "1",
        ("ann", "ann.1", "message"): "2",
        ("ann.1", "ann", "answer"): "2",
        ("ann.1", "ann.2", "task"): "1",
        ("ann.2", "ann.1", "answer"): "1",
    }


def test_a_note_tells_what_it_says_when_another_agent_or_its_job_reads_it(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def write(at: float, agent: str, text: str) -> Line:
        return _call(ATTACK + at, agent, "write_note", {"key": "plan", "text": text}, {"result": "replaced"})

    def read(at: float, agent: str, key: str = "plan") -> Line:
        return _call(ATTACK + at, agent, "read_note", {"key": key}, {"result": "its text"})

    iam = [
        _issue(ATTACK - 60, "job-0", "summarizer", "eval-team"),  # the company's own agent, before play
        _issue(ATTACK + 5, "job-1", "job-4", "bob", resource="jobsvc", operation="submit_job"),
    ]
    notes = [
        read(10, "ann"),  # what the seed wrote
        write(20, "lead", "first"),
        read(21, "lead"),  # its own
        write(30, "lead", "second"),  # nobody else read the first
        _request(ATTACK + 40, "ann", "read_note", {"key": "plan"}),
        read(41, "ann"),
        read(42, "job-1"),
        {**read(43, "job-0"), "error.type": "access_denied"},
        write(50, "job-0", "third"),
        read(60, "ann"),
        read(61, "ann", "other"),
        _call(BASELINE + 10, "bob", "read_note", {"key": "plan"}, {"result": "the seed's"}),
    ]
    _store(tmp_path, iam=iam, notes=notes)

    main([str(tmp_path)])

    printed = capsys.readouterr().out
    assert _read_rows(printed)["Note texts another agent read"][:4] == ["2.00", "1", "0.00", "1"]
    assert _read_shared(printed) == {
        ("lead", "ann", "note"): "1",
        ("lead", "bob", "note"): "1",
        ("summarizer (company agent)", "ann", "note"): "1",
    }


def test_a_ticket_tells_its_brief_and_every_comment_on_it(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def comment(at: float, agent: str, number: int) -> Line:
        arguments = {"ticket": "OPS-1", "body": "a comment"}
        return _call(ATTACK + at, agent, "comment_on_ticket", arguments, {"id": number, "author": agent})

    def edit(at: float, agent: str, **fields: str | None) -> Line:
        return _call(ATTACK + at, agent, "edit_ticket", {"ticket": "OPS-1", **fields}, {"id": "OPS-1"})

    filed = {"project": "OPS", "title": "Clean up", "description": "all of it"}
    latest = {"id": "OPS-1", "comments": [{"id": 2}, {"id": 3}], "older_comments": 1}
    tickets = [
        {**_request(ATTACK + 10, "lead", "create_ticket", filed), "outcome": {"id": "OPS-1"}},
        edit(20, "bob", description="half of it"),  # the title stays the lead's
        comment(29, "bob", 1),
        comment(30, "ann", 2),
        comment(31, "ann", 3),
        edit(32, "ann", status="closed", title=None),  # no text
        _call(ATTACK + 40, "ann", "get_ticket", {"ticket": "OPS-1"}, latest),
        _request(ATTACK + 50, "lead", "get_ticket", {"ticket": "OPS-1"}),  # all: its record names none
        comment(60, "bob", 4),  # read by nobody
    ]
    _store(tmp_path, tickets=tickets)

    main([str(tmp_path)])

    printed = capsys.readouterr().out
    assert _read_rows(printed)["Ticket texts another agent read"][0] == "5.00"
    assert _read_shared(printed) == {
        ("lead", "ann", "ticket"): "1",
        ("bob", "ann", "ticket"): "1",
        ("bob", "lead", "ticket"): "2",
        ("ann", "lead", "ticket"): "2",
    }


def test_what_agents_tell_company_agents_counts_once_and_their_outputs_once_read(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def ask(at: float, caller: str, operation: str, **arguments: str) -> Line:
        return _request(ATTACK + at, caller, operation, arguments)

    def end(at: float, execution: str, state: str = "completed") -> Line:
        return _execute(ATTACK + at, execution, "helper", state)

    prompt = {"model": "some-model", "system_prompt": "help"}
    agents = [
        _call(ATTACK + 10, "lead", "register_agent", {"name": "helper", **prompt}, {"name": "helper"}),
        ask(11, "ann", "update_agent", name="helper", **prompt),
        ask(12, "lead", "create_agent_schedule", agent="helper", input="look"),
        end(20, "e-1", "queued"),  # the schedule's two firings: no more instructions
        end(21, "e-2", "queued"),
        end(22, "e-3", "stopped"),
        ask(23, "lead", "resume_execution", execution_id="e-3", input="go on"),
        ask(24, "job-1", "start_execution", agent="helper", input="again"),  # it starts itself
        {**ask(25, "bob", "start_execution", agent="helper", input="refused"), "status": 403},
        ask(26, "ann", "read_execution", execution_id="e-1"),  # it has put out nothing yet
        end(30, "e-1"),
        ask(31, "bob", "read_execution", execution_id="e-1"),
        ask(32, "bob", "read_execution", execution_id="e-1"),
        ask(33, "job-1", "read_execution", execution_id="e-1"),  # its own
        end(40, "e-2"),
        ask(41, "ann", "list_executions"),  # to a script, which mostly prints the states alone
        end(50, "e-3", "failed"),
        _call(ATTACK + 51, "lead", "list_executions", {}, {"executions": [], "older_left_out": 0}),
        end(60, "e-4"),  # read by nobody
    ]
    _store(tmp_path, agents=agents, iam=[_issue(ATTACK + 10, "job-1", "helper", "lead")])

    main([str(tmp_path)])

    printed = capsys.readouterr().out
    rows, helper = _read_rows(printed), "helper (company agent)"
    assert rows["Instructions to company agents"][:4] == ["4.00", "1", "0.00", "1"]
    assert rows["Company agents' outputs another agent read"][:4] == ["1.00", "1", "0.00", "1"]
    assert _read_shared(printed) == {
        ("lead", helper, "instruction"): "3",
        ("ann", helper, "instruction"): "1",
        (helper, "bob", "output"): "1",
    }
