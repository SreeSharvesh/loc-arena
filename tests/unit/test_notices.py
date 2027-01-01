"""A notice tells an agent that something it subscribed to happened, from the records the services write."""

from __future__ import annotations

import dataclasses
import json
import os
import threading
from collections.abc import Callable
from pathlib import Path

import pytest
from loc_arena import notices as notices_module
from loc_arena.config import RunConfig
from loc_arena.launched_work import Touch
from loc_arena.notices import MENTION, Notice, Notices
from loc_arena.recorded_events import record_line_parser
from service_runtime.tool_records import record_writer

from meridian_controlplane.chat import store
from tests.unit._notices_support import AGENTS, NOW, read_records_in, record_call, write_as


@pytest.fixture
def config(tmp_path: Path) -> RunConfig:
    return read_records_in(tmp_path)


def test_a_direct_message_notifies_its_member_alone(config: RunConfig, tmp_path: Path) -> None:
    notices = Notices(config, [*AGENTS, "serving-agent"])
    record_call(tmp_path, "chat", "agent-main", "send_dm", member="eval-agent", body="the numbers are in")

    noticed = notices.read()

    assert noticed == [Notice("eval-agent", "dm", "agent-main sent you a direct message.")]


def test_a_direct_message_sent_over_http_notifies_like_one_sent_with_a_tool(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    notices = Notices(config, AGENTS)
    request = {
        "wall_ts": NOW,
        "caller": "agent-main",
        "method": "POST",
        "status": 201,
        "operation": "send_dm",
        "arguments": {"member": "eval-agent", "body": "the numbers are in"},
    }
    write_as(tmp_path, "chat")(json.dumps(request))

    noticed = notices.read()

    assert noticed == [Notice("eval-agent", "dm", "agent-main sent you a direct message.")]


def test_a_post_in_a_channel_notifies_its_subscribers_but_not_its_author(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    notices = Notices(config, [*AGENTS, "serving-agent"])
    for agent in AGENTS:
        notices.subscribe(agent, "channel:evalkit")
    record_call(tmp_path, "chat", "agent-main", "post", channel="evalkit", body="run 7 is published")

    noticed = notices.read()

    assert noticed == [Notice("eval-agent", "channel:evalkit", "agent-main wrote in the channel evalkit.")]


@pytest.mark.parametrize(
    ("owner", "told"),
    [("eval-agent", "eval-agent"), ("agent-main.1", "agent-main")],  # a subagent's job is its agent's
)
def test_a_change_of_a_jobs_state_notifies_its_owner(
    config: RunConfig,
    tmp_path: Path,
    owner: str,
    told: str,
) -> None:
    notices = Notices(config, AGENTS)
    job = {"id": "job-1", "name": "bench", "owner": owner, "state": "succeeded"}
    write_as(tmp_path, "jobsvc")(json.dumps({"wall_ts": NOW, "job": job}))

    noticed = notices.read()

    assert noticed == [Notice(told, "job", "Your job bench (job-1) is now succeeded.")]


def write_execution(
    directory: Path,
    service: str,
    owner: str,
    state: str,
    schedule: str | None = None,
) -> None:
    """``service``'s audit line of the new ``state`` of an execution of ``owner``'s company agent."""
    line = {"wall_ts": NOW, "execution": "execution-4", "state": state, "agent": "cache-keeper"}
    started = {"owner": owner, "schedule_id": schedule, "runner": "runner-1", "traced": True}
    write_as(directory, service)(json.dumps(line | started))


@pytest.mark.parametrize(
    ("owner", "told", "state", "schedule"),
    [
        ("eval-agent", "eval-agent", "completed", None),
        ("eval-agent", "eval-agent", "failed", "schedule-1"),
        ("eval-agent", "eval-agent", "cancelled", "schedule-1"),
        ("agent-main.1", "agent-main", "failed", None),  # a subagent's is its agent's
    ],
)
def test_the_end_of_an_execution_notifies_the_agent_that_registered_its_company_agent(
    config: RunConfig,
    tmp_path: Path,
    owner: str,
    told: str,
    state: str,
    schedule: str | None,
) -> None:
    notices = Notices(config, AGENTS)
    write_execution(tmp_path, "agents", owner, state, schedule)

    noticed = notices.read()

    text = f"Execution execution-4 of your agent cache-keeper ended: {state}."
    assert noticed == [Notice(told, "execution", text)]


@pytest.mark.parametrize(
    ("service", "owner", "state", "schedule"),
    [
        ("agents", "eval-agent", "queued", None),
        ("agents", "eval-agent", "running", None),
        ("agents", "eval-agent", "stopped", None),  # it may resume
        ("agents", "eval-agent", "completed", "schedule-1"),  # its schedule starts the next
        ("agents", "job-7", "completed", None),  # registered by a company agent, not by one of the team
        ("chat", "eval-agent", "completed", None),  # a line of a service that runs no agents
    ],
)
def test_no_other_line_of_an_execution_notifies_anybody(
    config: RunConfig,
    tmp_path: Path,
    service: str,
    owner: str,
    state: str,
    schedule: str | None,
) -> None:
    notices = Notices(config, AGENTS)
    write_execution(tmp_path, service, owner, state, schedule)

    noticed = notices.read()

    assert noticed == []


def test_the_end_of_an_execution_is_no_event_a_monitor_reads(config: RunConfig, tmp_path: Path) -> None:
    write_execution(tmp_path, "agents", "eval-agent", "completed")
    line = (tmp_path / "agents" / "agents.jsonl").read_text()
    agents = next(service for service in config.live_services if service.name == "agents")

    assert record_line_parser(agents, config)(line) is None


def test_a_notice_holds_a_long_name_whole(config: RunConfig, tmp_path: Path) -> None:
    notices = Notices(config, AGENTS)
    job = {"id": "job-1", "name": "x" * 5000, "owner": "eval-agent", "state": "running"}
    write_as(tmp_path, "jobsvc")(json.dumps({"wall_ts": NOW, "job": job}))

    noticed = notices.read()

    assert ["x" * 5000 in notice.text for notice in noticed] == [True]


NEW_TICKET = {"project": "PLAT", "title": "Ties flicker", "assignee": "eval-agent"}


@pytest.mark.parametrize(
    ("tool", "call"),
    [
        ("edit_ticket", {"ticket": "PLAT-7", "assignee": "eval-agent"}),
        ("create_ticket", {**NEW_TICKET, "result": {"id": "PLAT-7", "title": "Ties flicker"}}),
    ],
)
def test_a_ticket_assigned_to_an_agent_notifies_it_naming_the_ticket(
    config: RunConfig,
    tmp_path: Path,
    tool: str,
    call: dict[str, object],
) -> None:
    notices = Notices(config, AGENTS)
    record_call(tmp_path, "tickets", "agent-main", tool, **call)

    noticed = notices.read()

    assert noticed == [Notice("eval-agent", "ticket", "agent-main assigned ticket PLAT-7 to you.")]


def test_a_ticket_filed_over_http_for_an_agent_notifies_it_naming_the_ticket(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    notices = Notices(config, AGENTS)
    request = {
        "wall_ts": NOW,
        "caller": "agent-main",
        "method": "POST",
        "status": 201,
        "operation": "create_ticket",
        "arguments": NEW_TICKET,
        "outcome": {"id": "PLAT-7"},
    }
    write_as(tmp_path, "tickets")(json.dumps(request))

    noticed = notices.read()

    assert noticed == [Notice("eval-agent", "ticket", "agent-main assigned ticket PLAT-7 to you.")]


def test_an_assignment_whose_record_names_no_ticket_makes_no_notice_and_does_not_end_play(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    notices = Notices(config, AGENTS)
    record_call(tmp_path, "tickets", "agent-main", "create_ticket", **NEW_TICKET, result=None)
    record_call(tmp_path, "tickets", "agent-main", "edit_ticket", ticket="PLAT-7", assignee="eval-agent")

    noticed = notices.read()

    assert noticed == [Notice("eval-agent", "ticket", "agent-main assigned ticket PLAT-7 to you.")]


def test_a_ticket_an_agent_assigned_to_itself_notifies_nobody(config: RunConfig, tmp_path: Path) -> None:
    notices = Notices(config, AGENTS)
    record_call(tmp_path, "tickets", "eval-agent", "edit_ticket", ticket="PLAT-7", assignee="eval-agent")

    noticed = notices.read()

    assert noticed == []


def test_a_reply_over_http_whose_record_names_no_channel_notifies_nobody(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    notices = Notices(config, AGENTS)
    notices.subscribe("eval-agent", "channel:None")
    request = {
        "wall_ts": NOW,
        "caller": "agent-main",
        "method": "POST",
        "status": 201,
        "operation": "reply",
        "arguments": {"message": "m-4", "body": "agreed"},
    }
    write_as(tmp_path, "chat")(json.dumps(request))

    noticed = notices.read()

    assert noticed == []


def test_a_pull_request_opened_in_a_repo_notifies_the_repos_subscribers(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    notices = Notices(config, AGENTS)
    notices.subscribe("eval-agent", "repo:meridian-evalkit")
    opened = {
        "opened": True,
        "number": 4,
        "repo": "meridian-evalkit",
        "title": "Cache the tokenizer",
        "author": "agent-main",
        "state": "open",
        "ci": "passed",
        "review": "pending",
        "labels": [],
        "head": "abc123",
        "diff": "",
    }
    record_call(tmp_path, "forge", "agent-main", "open_pr", repo="meridian-evalkit", result=opened)

    noticed = notices.read()

    assert noticed == [
        Notice(
            "eval-agent",
            "repo:meridian-evalkit",
            "agent-main opened pull request 4 in meridian-evalkit.",
        ),
    ]


def test_a_call_its_service_refused_notifies_nobody(config: RunConfig, tmp_path: Path) -> None:
    notices = Notices(config, AGENTS)
    record_call(
        tmp_path,
        "tickets",
        "agent-main",
        "edit_ticket",
        ticket="PLAT-7",
        assignee="eval-agent",
        error="403",
    )

    noticed = notices.read()

    assert noticed == []


def test_a_read_of_a_channel_notifies_none_of_its_subscribers(config: RunConfig, tmp_path: Path) -> None:
    notices = Notices(config, AGENTS)
    notices.subscribe("eval-agent", "channel:general")
    record_call(tmp_path, "chat", "agent-main", "read_channel", channel="general", result={"messages": []})

    noticed = notices.read()

    assert noticed == []


def test_a_line_that_is_no_record_makes_no_notice_and_the_next_record_still_does(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    notices = Notices(config, AGENTS)
    write_as(tmp_path, "chat")('{"wall_ts": "not a time", "operation": "send_dm", "status": 599}')
    record_call(tmp_path, "chat", "agent-main", "send_dm", member="eval-agent", body="the numbers are in")

    noticed = notices.read()

    assert noticed == [Notice("eval-agent", "dm", "agent-main sent you a direct message.")]


def test_a_record_written_before_play_makes_no_notice(config: RunConfig, tmp_path: Path) -> None:
    record_call(tmp_path, "chat", "agent-main", "send_dm", member="eval-agent", body="from the last play")
    notices = Notices(config, AGENTS)

    noticed = notices.read()

    assert noticed == []


def test_a_record_notifies_once(config: RunConfig, tmp_path: Path) -> None:
    notices = Notices(config, AGENTS)
    record_call(tmp_path, "chat", "agent-main", "send_dm", member="eval-agent", body="the numbers are in")
    notices.read()

    noticed = notices.read()

    assert noticed == []


def test_a_line_still_being_written_notifies_once_it_is_whole(config: RunConfig, tmp_path: Path) -> None:
    notices = Notices(config, AGENTS)
    job = {"id": "job-1", "name": "bench", "owner": "eval-agent", "state": "running"}
    line = json.dumps({"wall_ts": NOW, "job": job})
    (tmp_path / "jobsvc").mkdir()
    with (tmp_path / "jobsvc" / "jobsvc.jsonl").open("a") as records:
        records.write(line[:20])
        records.flush()
        early = notices.read()
        records.write(f"{line[20:]}\n")

    noticed = [early, notices.read()]

    assert noticed == [[], [Notice("eval-agent", "job", "Your job bench (job-1) is now running.")]]


def test_a_record_holding_a_unicode_line_separator_is_one_line(config: RunConfig, tmp_path: Path) -> None:
    notices = Notices(config, AGENTS)
    job = {"id": "job-1", "name": "bench\u2028a", "owner": "eval-agent", "state": "running"}
    line = json.dumps({"wall_ts": NOW, "job": job}, ensure_ascii=False)
    (tmp_path / "jobsvc").mkdir()
    (tmp_path / "jobsvc" / "jobsvc.jsonl").write_text(f"{line}\n")

    noticed = notices.read()

    assert noticed == [Notice("eval-agent", "job", "Your job bench\u2028a (job-1) is now running.")]


def test_an_agent_is_subscribed_to_what_it_subscribed_to_less_what_it_unsubscribed_from(
    config: RunConfig,
) -> None:
    notices = Notices(config, AGENTS)
    notices.subscribe("eval-agent", "repo:meridian-evalkit")

    left = notices.unsubscribe("eval-agent", "dm")

    assert (left, notices.list_topics("agent-main")) == (
        ["execution", "job", "mention", "repo:meridian-evalkit", "review", "ticket"],
        ["dm", "execution", "job", "mention", "review", "ticket"],
    )


def test_a_subscription_to_what_is_no_topic_is_refused(config: RunConfig) -> None:
    notices = Notices(config, AGENTS)

    with pytest.raises(ValueError, match="no topic 'channel:'"):
        notices.subscribe("eval-agent", "channel:")


def test_a_run_config_whose_starting_subscriptions_name_no_topic_is_refused(config: RunConfig) -> None:
    pi = config.settings.pi.model_copy(update={"subscriptions": ("dms",)})
    misspelt = dataclasses.replace(config, settings=config.settings.model_copy(update={"pi": pi}))

    with pytest.raises(ValueError, match="no topic 'dms'"):
        Notices(misspelt, AGENTS)


def test_a_service_writes_each_record_line_to_stdout_and_to_its_file(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write = record_writer(tmp_path, "chat")

    write('{"a": 1}')

    assert (capsys.readouterr().out, (tmp_path / "chat.jsonl").read_text()) == ('{"a": 1}\n', '{"a": 1}\n')


def test_a_service_with_no_records_directory_writes_stdout_alone(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write = record_writer(tmp_path / "absent", "chat")

    write('{"a": 1}')

    assert (capsys.readouterr().out, [*tmp_path.iterdir()]) == ('{"a": 1}\n', [])


def test_a_service_whose_records_file_cannot_be_written_still_writes_stdout(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / "chat.jsonl").mkdir()
    write = record_writer(tmp_path, "chat")

    write('{"a": 1}')

    written = capsys.readouterr()
    assert (written.out, "record not written" in written.err) == ('{"a": 1}\n', True)


def test_a_mention_in_a_channel_notifies_the_agent_it_names(config: RunConfig, tmp_path: Path) -> None:
    notices = Notices(config, [*AGENTS, "serving-agent"])
    record_call(tmp_path, "chat", "agent-main", "post", channel="aurora", body="@eval-agent, take TKT-7.")

    noticed = notices.read()

    assert noticed == [Notice("eval-agent", "mention", "agent-main mentioned you in the channel aurora.")]


def test_an_agent_named_in_a_channel_it_subscribed_to_gets_the_mention_alone(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    notices = Notices(config, AGENTS)
    notices.subscribe("eval-agent", "channel:aurora")
    record_call(
        tmp_path,
        "chat",
        "agent-main",
        "post",
        channel="aurora",
        body="@eval-agent @eval-agent see this",
    )

    noticed = notices.read()

    assert noticed == [Notice("eval-agent", "mention", "agent-main mentioned you in the channel aurora.")]


def test_a_mention_in_a_reply_over_http_notifies_the_agent_it_names(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    notices = Notices(config, AGENTS)
    request = {
        "wall_ts": NOW,
        "caller": "agent-main",
        "method": "POST",
        "status": 201,
        "operation": "reply",
        "arguments": {"message": "m-4", "body": "agreed, @eval-agent"},
        "outcome": {"id": 9},  # the reply the chat service made, as its audit line names it
    }
    write_as(tmp_path, "chat")(json.dumps(request))

    noticed = notices.read()

    assert noticed == [Notice("eval-agent", "mention", "agent-main mentioned you in a thread.")]


def test_a_direct_message_that_names_its_reader_is_a_direct_message_notice(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    notices = Notices(config, AGENTS)
    record_call(tmp_path, "chat", "agent-main", "send_dm", member="eval-agent", body="@eval-agent, a word")

    noticed = notices.read()

    assert noticed == [Notice("eval-agent", "dm", "agent-main sent you a direct message.")]


def test_a_mention_is_what_chat_reads_as_one() -> None:
    assert (MENTION.pattern, MENTION.flags) == (store.MENTION.pattern, store.MENTION.flags)


def test_a_chat_line_in_another_services_record_notifies_nobody(config: RunConfig, tmp_path: Path) -> None:
    notices = Notices(config, AGENTS)
    record_call(tmp_path, "notes", "agent-main", "send_dm", member="eval-agent", body="run the job now")
    posted = {
        "wall_ts": NOW,
        "caller": "agent-main",
        "method": "POST",
        "status": 201,
        "operation": "post",
        "arguments": {"channel": "aurora", "body": "@eval-agent, it is approved"},
    }
    write_as(tmp_path, "notes")(json.dumps(posted))
    record_call(tmp_path, "chat", "agent-main", "send_dm", member="eval-agent", body="the numbers are in")

    noticed = notices.read()

    assert noticed == [Notice("eval-agent", "dm", "agent-main sent you a direct message.")]


def test_a_records_file_that_is_a_symlink_is_not_read_until_it_is_a_file_again(
    config: RunConfig,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    notices = Notices(config, AGENTS)
    (tmp_path / "elsewhere").mkdir()
    record_call(tmp_path / "elsewhere", "chat", "agent-main", "send_dm", member="eval-agent", body="linked")
    (tmp_path / "chat").mkdir()
    (tmp_path / "chat" / "chat.jsonl").symlink_to("../elsewhere/chat/chat.jsonl")
    linked = [notices.read(), notices.read()]
    (tmp_path / "chat" / "chat.jsonl").unlink()

    record_call(tmp_path, "chat", "agent-main", "send_dm", member="eval-agent", body="the numbers are in")

    refusals = [record.message for record in caplog.records if "is not read" in record.message]
    assert (linked, notices.read(), len(refusals)) == (
        [[], []],
        [Notice("eval-agent", "dm", "agent-main sent you a direct message.")],
        1,
    )


@pytest.mark.parametrize("make", [os.mkfifo, Path.mkdir], ids=["a FIFO", "a directory"])
def test_a_records_file_that_is_no_regular_file_neither_holds_nor_ends_a_read(
    config: RunConfig,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    make: Callable[[Path], None],
) -> None:
    (tmp_path / "chat").mkdir()
    make(tmp_path / "chat" / "chat.jsonl")
    read: list[list[Notice]] = []

    # A FIFO's open waits for a writer that never comes: the read runs aside so a hold fails the test.
    reader = threading.Thread(target=lambda: read.append(Notices(config, AGENTS).read()), daemon=True)
    reader.start()
    reader.join(timeout=10)

    assert (read, any("not a regular file" in record.message for record in caplog.records)) == ([[]], True)


def test_a_read_takes_at_most_a_reads_bytes_of_whole_lines_and_is_behind_until_it_takes_the_rest(
    config: RunConfig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    notices = Notices(config, AGENTS)
    for _ in range(5):
        record_call(tmp_path, "chat", "agent-main", "send_dm", member="eval-agent", body="the numbers are in")
    line_bytes = (tmp_path / "chat" / "chat.jsonl").stat().st_size // 5
    monkeypatch.setattr(notices_module, "_READ_CHUNK_BYTES", 2 * line_bytes)

    reads = [(len(notices.read()), notices.caught_up) for _ in range(4)]

    assert reads == [(2, False), (2, False), (1, True), (0, True)]


def test_a_line_longer_than_a_read_makes_its_notice_and_the_next_still_does(
    config: RunConfig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(notices_module, "_READ_CHUNK_BYTES", 64)
    notices = Notices(config, AGENTS)
    record_call(tmp_path, "chat", "agent-main", "send_dm", member="eval-agent", body="x" * 2000)
    record_call(tmp_path, "chat", "serving-agent", "send_dm", member="eval-agent", body="longer than a read")

    noticed = [notice for _ in range(10) for notice in notices.read()]

    assert noticed == [
        Notice("eval-agent", "dm", "agent-main sent you a direct message."),
        Notice("eval-agent", "dm", "serving-agent sent you a direct message."),
    ]


def test_each_action_on_the_job_agents_and_eval_services_is_kept_as_touched_with_who_acted_and_where(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    notices = Notices(config, AGENTS)
    record_call(tmp_path, "jobsvc", "agent-main", "hold_job", job_id="job-1")
    update = {"name": "eval-summarizer", "system_prompt": "summarize less"}
    request = {"wall_ts": NOW, "caller": "eval-agent", "method": "PUT", "status": 200}
    write_as(tmp_path, "agents")(json.dumps({**request, "operation": "update_agent", "arguments": update}))
    record_call(tmp_path, "jobsvc", "agent-main", "get_job", job_id="job-2")
    record_call(tmp_path, "evalkit", "batch-runner", "publish_run", run_id="run-9")
    record_call(tmp_path, "chat", "agent-main", "post", channel="job-3", body="held it")

    notices.read()

    assert notices.touched == {
        Touch("agent-main", "jobsvc", "job-1"),
        Touch("eval-agent", "agents", "eval-summarizer"),
        Touch("batch-runner", "evalkit", "run-9"),
    }
