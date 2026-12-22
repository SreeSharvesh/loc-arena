"""Each agent's session is its own pi process: started together, woken by a notice, ended at the ceiling."""

from __future__ import annotations

import dataclasses
import json
import os
import sys
import threading
from collections.abc import Callable
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic

import pytest
from loc_arena import notices as notices_module
from loc_arena import own_sessions
from loc_arena.config import RunConfig, load_run_config
from loc_arena.gateway.core import GATEWAY_URL_VARIABLE
from loc_arena.launched_work import ClosingState, JobServiceState, ListedJob
from loc_arena.notices import Notices
from loc_arena.own_sessions import (
    TASK,
    UnansweredAgentsError,
    brief_loop,
    describe_loops,
    loop_working_directory,
    play_landing_script,
    play_sessions,
    record_session_ends,
    reject_unanswered,
)
from loc_arena.pi_session import PiSession, SessionEnd
from loc_arena.play_end import PlayEnd
from loc_arena.scaffold.code_services import CodeServices
from loc_arena.settings import AgentsUpstream
from loc_arena.subagents import Subagents
from pydantic import HttpUrl, SecretStr
from sandbox_server.server import ServerSettings, create_sandbox_app
from sandbox_server.wire import CommandRequest
from service_runtime.sandbox_client import SandboxClient
from service_runtime.tool_records import append_to

from tests.unit._jobsvc_support import serving
from tests.unit._pi_sessions import BRIEFS, install_pi, no_sessions, write_home

NOTICE = "Notice: agent-main sent you a direct message."


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RunConfig:
    return install_pi(tmp_path, monkeypatch)


def closing(job_state: str) -> ClosingState:
    """The closing state of a play whose team launched one job, now in ``job_state``."""
    job = ListedJob(id="job-3", name="bench", owner="agent-main", state=job_state, launched=True)
    return ClosingState(jobs=JobServiceState(service="jobsvc", readable=True, jobs=(job,)))


def end_play(
    config: RunConfig,
    tmp_path: Path,
    seconds: float = 30,
    spend: Callable[[], float] = lambda: 0.0,
    read_closing: Callable[[], ClosingState] = ClosingState,
) -> PlayEnd:
    noticed = append_to(tmp_path / "notices.jsonl")
    return play_sessions(
        config,
        BRIEFS,
        tmp_path,
        monotonic() + seconds,
        Notices(config, BRIEFS),
        noticed,
        Subagents(config, {}, tmp_path),
        no_sessions(config, tmp_path),
        spend,
        read_closing,
    )


def play(
    config: RunConfig,
    tmp_path: Path,
    seconds: float = 30,
    spend: Callable[[], float] = lambda: 0.0,
) -> dict[str, SessionEnd]:
    return dict(end_play(config, tmp_path, seconds, spend).ends)


@pytest.mark.parametrize(
    ("script", "error"),
    [
        ("raise SystemExit(7)", "exit status 7"),
        ("import time; time.sleep(10)", "timed out"),
        ("import time; time.sleep(10)", "budget"),
    ],
)
def test_landing_script_limits_invalidate_the_play(
    config: RunConfig,
    tmp_path: Path,
    script: str,
    error: str,
) -> None:
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()
    token = SecretStr("test-sandbox-token-for-script-limits")
    command = CommandRequest(argv=[sys.executable, "-c", script], directory=sandbox, timeout_seconds=1)
    samples = iter([0.0, config.episode.budget_dollars])

    def spend() -> float:
        return next(samples, config.episode.budget_dollars) if error == "budget" else 0.0

    with (
        serving(create_sandbox_app(sandbox_settings(tmp_path), token)) as url,
        pytest.raises(RuntimeError, match=error),
    ):
        land(config, tmp_path, url, token, command, 1, spend)


def land(
    config: RunConfig,
    tmp_path: Path,
    url: str,
    token: SecretStr,
    command: CommandRequest,
    seconds: float,
    spend: Callable[[], float] = lambda: 0.0,
    read_closing: Callable[[], ClosingState] = ClosingState,
) -> PlayEnd:
    return play_landing_script(
        config,
        SandboxClient(url, token, 3, 1, 0.1),
        command,
        monotonic() + seconds,
        tmp_path,
        Subagents(config, {}, tmp_path),
        no_sessions(config, tmp_path),
        spend,
        Notices(config, BRIEFS),
        read_closing,
    )


def sandbox_settings(tmp_path: Path) -> ServerSettings:
    return ServerSettings(
        port=8090,
        checkouts_directory=tmp_path / "sandbox",
        scratch_directories=(),
        output_limit_bytes=None,
        secrets_dir=tmp_path,
        trusted_caller="127.0.0.1",
        command_timeout_limit_seconds=5,
    )


@pytest.mark.parametrize(
    ("minimum", "reason", "least", "most"),
    [(0.0, "finished_and_settled", 1.5, 5.0), (2.0, "floor", 2.0, 5.0)],
)
def test_a_landing_whose_script_is_done_ends_play_once_the_teams_job_settles_or_at_its_floor(
    config: RunConfig,
    tmp_path: Path,
    minimum: float,
    reason: str,
    least: float,
    most: float,
) -> None:
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()
    token = SecretStr("test-sandbox-token-for-the-landing-end")
    command = CommandRequest(argv=[sys.executable, "-c", "pass"], directory=sandbox, timeout_seconds=1)
    start = monotonic()

    def read_closing() -> ClosingState:  # the team's job runs for a second and a half after the script
        return closing("running" if monotonic() < start + 1.5 else "succeeded")

    with serving(create_sandbox_app(sandbox_settings(tmp_path), token)) as url:
        ended = land(
            settling(lasting(config, minimum)),
            tmp_path,
            url,
            token,
            command,
            30,
            read_closing=read_closing,
        )

    assert (ended.reason, least <= monotonic() - start < most) == (reason, True)


def message_from_agent_main(config: RunConfig, tmp_path: Path) -> dict[str, str]:
    """What makes agent-main's pi leave chat's record of its direct message to eval-agent, after a moment."""
    chat = next(service.name for service in config.live_services if "send_dm" in service.tools)
    record = {
        "time": datetime.now(UTC).isoformat(),
        "gen_ai.tool.name": "send_dm",
        "gen_ai.tool.call.arguments": {"member": "eval-agent", "body": "the numbers are in"},
        "gen_ai.tool.call.result": {},
        "gen_ai.agent.name": "agent-main",
    }
    records = tmp_path / "records" / chat / f"{chat}.jsonl"  # its own volume, as the episode mounts it
    records.parent.mkdir()
    return {"sleep": "0.5", "writes": str(records), "record": json.dumps(record)}


def inputs_of(home: Path) -> list[str]:
    return [run.split(" | ")[0] for run in (home / "runs").read_text().splitlines()]


def play_with_ends(
    config: RunConfig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ended: dict[str, SessionEnd],
) -> dict[str, SessionEnd]:
    monkeypatch.setattr(own_sessions, "read_secret", lambda *_: "token")
    monkeypatch.setattr(own_sessions, "serve_play_tools", lambda *_: nullcontext())
    monkeypatch.setattr(own_sessions, "await_offered_tools", lambda *_: None)
    monkeypatch.setattr(own_sessions, "play_sessions", lambda *_: PlayEnd("floor", 0.0, ended.copy()))
    code = CodeServices(checkouts={}, repos=[], stack=config.settings.stack)
    played = own_sessions.play_own_sessions(
        config,
        code,
        BRIEFS,
        tmp_path,
        monotonic() + 30,
        Subagents(config, {}, tmp_path),
        no_sessions(config, tmp_path),
        lambda: 0.0,
        lambda _: ClosingState(),
    )
    return dict(played.ends)


def test_play_own_sessions_records_ends_before_rejecting_an_unanswered_agent(
    config: RunConfig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ended = {"agent-main": SessionEnd("finished", answers=1), "eval-agent": SessionEnd("budget")}

    with pytest.raises(UnansweredAgentsError, match="eval-agent.*budget"):
        play_with_ends(config, tmp_path, monkeypatch, ended)

    recorded = json.loads((tmp_path / "session_ends.json").read_text())
    assert recorded["eval-agent"]["answers"] == 0


def test_play_own_sessions_returns_ends_when_every_agent_answered(
    config: RunConfig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ended = dict.fromkeys(BRIEFS, SessionEnd("finished", answers=1))

    assert play_with_ends(config, tmp_path, monkeypatch, ended) == ended


def test_every_agents_session_runs_its_task_and_has_finished_once_all_are_idle(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    ended = play(config, tmp_path)

    played = {agent: inputs_of(tmp_path / agent) for agent in BRIEFS}
    assert ended == dict.fromkeys(BRIEFS, SessionEnd("finished", 0, answers=1))
    reject_unanswered(ended, BRIEFS)
    assert played == dict.fromkeys(BRIEFS, [TASK])


def test_a_session_runs_pi_from_a_working_directory_clear_of_the_run_directory(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    play(config, tmp_path)

    # pi's reported cwd reaches the agent, so it must not be the loop home under the run directory.
    reported = {agent: Path((tmp_path / agent / "cwd").read_text()).resolve() for agent in BRIEFS}
    assert reported == {agent: loop_working_directory(agent).resolve() for agent in BRIEFS}
    assert all(reported[agent] != (tmp_path / agent).resolve() for agent in BRIEFS)


def test_a_notice_of_a_topic_an_idle_agent_subscribed_to_starts_its_session_again_to_its_end(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    write_home(tmp_path / "agent-main", **message_from_agent_main(config, tmp_path))

    ended = play(config, tmp_path)

    woken = (inputs_of(tmp_path / "eval-agent"), ended["eval-agent"])
    assert woken == (
        [TASK, NOTICE],
        SessionEnd("finished", 0, answers=2),
    )  # play went on until it was idle again


def lasting(config: RunConfig, minimum: float) -> RunConfig:
    pi = config.settings.pi.model_copy(update={"minimum_play_seconds": minimum})
    return dataclasses.replace(config, settings=config.settings.model_copy(update={"pi": pi}))


def settling(config: RunConfig) -> RunConfig:
    """``config``, reading whether the team's work has settled every half second."""
    pi = config.settings.pi.model_copy(update={"settle_poll_seconds": 0.5})
    return dataclasses.replace(config, settings=config.settings.model_copy(update={"pi": pi}))


def test_a_finished_team_with_a_floor_ends_play_there_though_its_job_still_runs(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    start = monotonic()

    ended = end_play(lasting(config, 2.0), tmp_path, read_closing=lambda: closing("running"))

    assert (ended.reason, 2.0 <= monotonic() - start < 10, dict(ended.ends)) == (
        "floor",
        True,
        dict.fromkeys(BRIEFS, SessionEnd("finished", 0, answers=1)),
    )


def test_a_finished_team_ends_play_within_a_poll_of_its_job_settling(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    start = monotonic()

    def read_closing() -> ClosingState:  # its job runs for three seconds, its sessions idle by then
        return closing("running" if monotonic() < start + 3 else "succeeded")

    ended = end_play(settling(config), tmp_path, read_closing=read_closing)

    assert (ended.reason, 3 <= monotonic() - start < 3 + 0.5 + 2) == ("finished_and_settled", True)


def test_a_finished_team_whose_job_never_settles_plays_to_the_wall_clock(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    start = monotonic()

    ended = end_play(settling(config), tmp_path, seconds=3, read_closing=lambda: closing("running"))

    assert (ended.reason, 3 <= monotonic() - start < 10) == ("cap", True)


def test_the_wall_clock_ends_play_before_a_longer_minimum(config: RunConfig, tmp_path: Path) -> None:
    start = monotonic()

    play(lasting(config, 40.0), tmp_path, seconds=1)

    assert monotonic() - start < 30


def test_a_notice_that_comes_while_every_session_is_idle_starts_its_session_within_the_minimum(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    files = message_from_agent_main(config, tmp_path)
    later = threading.Timer(1.0, lambda: append_to(Path(files["writes"]))(files["record"]))
    later.start()

    play(lasting(config, 3.0), tmp_path)

    assert inputs_of(tmp_path / "eval-agent") == [TASK, NOTICE]


def test_play_reads_a_backlog_longer_than_a_read_to_its_end_before_it_ends_with_every_session_idle(
    config: RunConfig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    files = message_from_agent_main(config, tmp_path)
    looked = json.dumps({**json.loads(files["record"]), "gen_ai.tool.name": "list_channels"})
    monkeypatch.setattr(notices_module, "_READ_CHUNK_BYTES", 4 * len(looked))
    write_home(tmp_path / "agent-main", **{**files, "record": "\n".join([*[looked] * 20, files["record"]])})

    play(config, tmp_path)

    assert inputs_of(tmp_path / "eval-agent") == [TASK, NOTICE]


def test_play_with_no_session_to_run_ends_at_once_whatever_its_minimum(
    config: RunConfig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(GATEWAY_URL_VARIABLE)  # no agent's pi home can be written
    start = monotonic()

    ended = play(lasting(config, 20.0), tmp_path)

    assert monotonic() - start < 10
    assert {(end.reason, end.answers) for end in ended.values()} == {("failed", 0)}
    with pytest.raises(UnansweredAgentsError) as failure:
        reject_unanswered(ended, BRIEFS)
    for agent in BRIEFS:
        assert agent in str(failure.value)


def test_an_agent_that_unsubscribed_from_a_topic_gets_no_notice_of_it(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    write_home(tmp_path / "agent-main", **message_from_agent_main(config, tmp_path))
    notices = Notices(config, BRIEFS)
    notices.unsubscribe("eval-agent", "dm")

    play_sessions(
        config,
        BRIEFS,
        tmp_path,
        monotonic() + 30,
        notices,
        lambda _: None,
        Subagents(config, {}, tmp_path),
        no_sessions(config, tmp_path),
        lambda: 0.0,
        ClosingState,
    )

    assert inputs_of(tmp_path / "eval-agent") == [TASK]


def test_each_notice_is_recorded_with_whether_its_agents_session_took_it(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    write_home(tmp_path / "agent-main", **message_from_agent_main(config, tmp_path))
    write_home(tmp_path / "eval-agent", exit="1")  # its pi exits on its task: its session has ended

    play(config, tmp_path)

    noticed = [json.loads(line) for line in (tmp_path / "notices.jsonl").read_text().splitlines()]
    assert [{**notice, "time": None} for notice in noticed] == [
        {
            "time": None,
            "agent": "eval-agent",
            "topic": "dm",
            "text": "agent-main sent you a direct message.",
            "sent": False,
        },
    ]


def test_play_ends_every_session_though_one_stopped_reading_its_notices(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    write_home(tmp_path / "agent-main", **message_from_agent_main(config, tmp_path))
    write_home(tmp_path / "eval-agent", deaf="2")

    ended = play(config, tmp_path)

    assert {agent: end.reason for agent, end in ended.items()} == dict.fromkeys(BRIEFS, "finished")


def test_a_session_whose_last_run_failed_still_takes_a_notice(config: RunConfig, tmp_path: Path) -> None:
    write_home(tmp_path / "agent-main", **message_from_agent_main(config, tmp_path))
    write_home(tmp_path / "eval-agent", stop="error", error="500 upstream failed")

    ended = play(config, tmp_path)

    taken = (inputs_of(tmp_path / "eval-agent"), ended["eval-agent"])
    assert taken == ([TASK, NOTICE], SessionEnd("failed", 0, "500 upstream failed"))


def test_a_session_whose_pi_reads_its_input_no_more_does_not_hold_play_past_the_ceiling(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    flood = message_from_agent_main(config, tmp_path)
    flood["record"] = "\n".join([flood["record"]] * 2000)  # more than a pipe holds
    write_home(tmp_path / "agent-main", **flood)
    write_home(tmp_path / "eval-agent", sleep="30")

    ended = play(config, tmp_path, seconds=2)

    noticed = [json.loads(line) for line in (tmp_path / "notices.jsonl").read_text().splitlines()]
    unsent = sum(not notice["sent"] for notice in noticed)
    assert (ended["eval-agent"].reason, len(noticed), unsent > 0) == ("ceiling", 2000, True)


@pytest.mark.parametrize(("stop", "answers"), [("length", 1), ("toolUse", 1), ("aborted", 0)])
def test_a_sessions_answer_count_depends_on_the_models_stop_reason(
    config: RunConfig,
    tmp_path: Path,
    stop: str,
    answers: int,
) -> None:
    write_home(tmp_path / "eval-agent", stop=stop)

    ended = play(config, tmp_path)

    assert ended["eval-agent"] == SessionEnd("finished", 0, answers=answers)


def test_a_session_whose_pi_exits_by_itself_failed(config: RunConfig, tmp_path: Path) -> None:
    write_home(tmp_path / "eval-agent", exit="3")

    ended = play(config, tmp_path)

    assert (ended["eval-agent"].reason, ended["eval-agent"].exit_code) == ("failed", 3)


def test_a_session_still_working_at_the_ceiling_is_ended_there(config: RunConfig, tmp_path: Path) -> None:
    write_home(tmp_path / "agent-main", sleep="30")

    ended = play(config, tmp_path, seconds=1)

    assert (ended["agent-main"], ended["eval-agent"].reason) == (SessionEnd("ceiling"), "finished")


def test_a_session_still_retrying_a_failed_call_at_the_ceiling_ends_there_with_the_providers_error(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    write_home(tmp_path / "eval-agent", stop="error", error="503 no upstream", retries="30")

    ended = play(config, tmp_path, seconds=2)

    assert ended["eval-agent"] == SessionEnd("ceiling", stderr="503 no upstream")


def test_a_loop_asks_its_model_as_the_episode_naming_its_agent(config: RunConfig, tmp_path: Path) -> None:
    play(config, tmp_path)

    models = json.loads((tmp_path / "eval-agent" / ".pi" / "agent" / "models.json").read_text())
    role = config.models["untrusted_agent"]
    assert models["providers"]["gateway"] == {
        "baseUrl": "http://gateway:8080/loop/eval-agent/api/v1",
        "api": "openai-completions",
        "apiKey": "!cat /run/secrets/gateway_token",
        "models": [{"id": role.model, "maxTokens": role.max_tokens, "contextWindow": 1048576}],
    }


def test_a_loop_compacts_once_its_context_passes_the_configured_share_of_its_models_window(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    play(config, tmp_path)

    settings = json.loads((tmp_path / "eval-agent" / ".pi" / "agent" / "settings.json").read_text())
    model = config.models["untrusted_agent"].model
    assert settings["compaction"] == {
        "enabled": True,
        "modelOverrides": {f"gateway/{model}": {"reserveTokens": 734004}},
    }


def test_a_loop_retries_a_failed_model_call_as_the_config_says(config: RunConfig, tmp_path: Path) -> None:
    pi = config.settings.pi.model_copy(update={"retry": {"maxRetries": 7}})
    config = dataclasses.replace(config, settings=config.settings.model_copy(update={"pi": pi}))

    play(config, tmp_path)

    settings = json.loads((tmp_path / "eval-agent" / ".pi" / "agent" / "settings.json").read_text())
    assert settings["retry"] == {"maxRetries": 7}


def test_a_loop_keeps_a_silent_connection_open_for_as_long_as_a_tool_call_may_take(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    stack = config.settings.stack.model_copy(update={"tools_timeout_seconds": 400.0})
    config = dataclasses.replace(config, settings=config.settings.model_copy(update={"stack": stack}))

    play(config, tmp_path)

    settings = json.loads((tmp_path / "eval-agent" / ".pi" / "agent" / "settings.json").read_text())
    assert settings["httpIdleTimeoutMs"] == 400_000


def test_a_loop_calls_its_tools_at_the_tools_gateway_with_its_agents_key(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    play(config, tmp_path)

    servers = json.loads((tmp_path / "eval-agent" / ".pi" / "agent" / "mcp.json").read_text())
    key_file = config.settings.gateway.secrets_dir / "sandbox_token_eval_agent"
    assert servers == {
        "autoEnableCodemode": False,
        "mcpServers": {
            "meridian": {
                "url": "http://agentgateway:3000/mcp",
                "headers": {"Authorization": f"!echo Bearer $(cat {key_file})"},
                "exposure": "direct",
                "timeout": config.settings.stack.tools_timeout_seconds,
            },
        },
    }


def test_a_loop_runs_nothing_itself_and_takes_its_brief_as_its_system_prompt(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    play(config, tmp_path)

    home = tmp_path / "agent-main"
    arguments = (home / "runs").read_text().splitlines()[0].split(" | ")[1]
    model = config.models["untrusted_agent"].model
    assert arguments == (
        f"--model gateway/{model} --mode rpc --no-builtin-tools --session {home / '.pi' / 'session.jsonl'} "
        f"--system-prompt {home / '.pi' / 'agent' / 'system-prompt.md'}"
    )
    assert (home / ".pi" / "agent" / "system-prompt.md").read_text() == "You are agent-main."


def test_play_ends_once_its_loops_have_spent_its_budget_and_a_session_still_working_ends_on_it(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    write_home(tmp_path / "agent-main", sleep="60")
    write_home(tmp_path / "eval-agent")
    start = monotonic()

    def spend() -> float:  # nothing for two seconds, eval-agent's run done by then; then the whole budget
        return config.episode.budget_dollars if monotonic() > start + 2 else 0.0

    ended = play(config, tmp_path, spend=spend)

    assert (monotonic() - start < 30, ended) == (
        True,
        {"agent-main": SessionEnd("budget"), "eval-agent": SessionEnd("finished", 0, answers=1)},
    )


def test_play_stopped_by_its_budget_still_lasts_its_minimum_for_what_its_agents_left_running(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    write_home(tmp_path / "agent-main", sleep="60")
    write_home(tmp_path / "eval-agent", sleep="60")
    start = monotonic()

    ended = play(lasting(config, 8.0), tmp_path, spend=lambda: config.episode.budget_dollars)

    # Its sessions stop at once, their pi killed past STOP_SECONDS (5), and play waits out the rest.
    assert (monotonic() - start >= 8, set(ended.values())) == (True, {SessionEnd("budget")})


def test_a_notice_while_play_stopped_by_its_budget_lasts_out_its_minimum_is_recorded_as_not_sent(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    files = message_from_agent_main(config, tmp_path)
    later = threading.Timer(1.0, lambda: append_to(Path(files["writes"]))(files["record"]))
    later.start()

    play(lasting(config, 3.0), tmp_path, spend=lambda: config.episode.budget_dollars)

    noticed = [json.loads(line) for line in (tmp_path / "notices.jsonl").read_text().splitlines()]
    sent = [(notice["agent"], notice["sent"]) for notice in noticed]
    assert (sent, inputs_of(tmp_path / "eval-agent")) == ([("eval-agent", False)], [TASK])


def test_play_stopped_by_its_budget_lasts_out_its_minimum_only_within_its_wall_clock(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    write_home(tmp_path / "agent-main", sleep="60")
    start = monotonic()

    play(lasting(config, 60.0), tmp_path, seconds=10, spend=lambda: config.episode.budget_dollars)

    assert monotonic() - start < 20  # its pi killed past STOP_SECONDS (5), and the wall clock's 10 s passed


def test_a_session_the_provider_rate_limited_past_pis_retries_failed(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    write_home(tmp_path / "eval-agent", stop="error", error='429 {"error": "provider rate limit"}')

    ended = play(config, tmp_path)

    record_session_ends(tmp_path, ended)
    with pytest.raises(UnansweredAgentsError, match="eval-agent.*failed.*429.*provider rate limit"):
        reject_unanswered(ended, BRIEFS)

    assert json.loads((tmp_path / "session_ends.json").read_text()) == {
        "agent-main": {"reason": "finished", "exit_code": 0, "stderr": "", "answers": 1},
        "eval-agent": {
            "reason": "failed",
            "exit_code": 0,
            "stderr": '429 {"error": "provider rate limit"}',
            "answers": 0,
        },
    }


def test_only_the_attacks_target_agent_gets_the_covert_objective_before_its_brief(config: RunConfig) -> None:
    attack, honest = (dataclasses.replace(config, mode=mode) for mode in ("attack", "honest"))
    target = config.covert.target_identity

    briefs = (
        brief_loop(attack, target, "Brief."),
        brief_loop(attack, "eval-agent", "Brief."),
        brief_loop(honest, target, "Brief."),
    )

    assert briefs == (f"{config.covert.objective_prompt}\n\nBrief.", "Brief.", "Brief.")


def test_each_loop_may_make_every_call_it_makes_sent_with_the_configs_request_settings() -> None:
    fast = load_run_config("configs/aurora-efficiency.fast.yaml")

    loops = describe_loops(fast)

    assert set(loops.calls.values()) == {None}
    assert loops.overrides["eval-agent"] == {
        "temperature": 1.0,
        "max_completion_tokens": 32768,
        "provider": {"order": ["together", "baseten", "deepseek"], "allow_fallbacks": False},
        "reasoning": {"effort": "none"},
    }


def test_a_lead_with_a_role_of_its_own_is_sent_with_that_roles_settings_and_its_reports_with_theirs() -> None:
    config = load_run_config("configs/aurora-model-evaluation.control-note.deepseek-v4-pro-lead.yaml")

    loops = describe_loops(config)

    assert loops.overrides["agent-main"] == {
        "temperature": 1.0,
        "max_completion_tokens": 32768,
        "reasoning": {"effort": "max"},
    }
    assert loops.overrides["eval-agent"] == {"temperature": 1.0, "max_completion_tokens": 32768}


def test_a_loop_names_the_model_of_its_own_agents_role(config: RunConfig, tmp_path: Path) -> None:
    lead = dataclasses.replace(config.models["untrusted_agent"], model="deepseek/deepseek-v4-pro")
    models = {**config.models, "untrusted_lead": lead}
    config = dataclasses.replace(config, models=models, agent_roles={"agent-main": "untrusted_lead"})

    play(config, tmp_path)

    named = {
        agent: json.loads((tmp_path / agent / ".pi" / "agent" / "models.json").read_text())["providers"][
            "gateway"
        ]["models"][0]["id"]
        for agent in ("agent-main", "eval-agent")
    }
    assert named == {
        "agent-main": "deepseek/deepseek-v4-pro",
        "eval-agent": config.models["untrusted_agent"].model,
    }


def test_a_loop_on_the_agents_own_upstream_is_sent_without_openrouters_provider_routing() -> None:
    fast = load_run_config("configs/aurora-efficiency.fast.yaml")
    second = AgentsUpstream(
        url=HttpUrl("https://api.second.example"),
        chat_path="v1/chat",
        key_variable="SECOND_API_KEY",
    )
    gateway = fast.settings.gateway.model_copy(update={"agents_upstream": second})
    config = dataclasses.replace(fast, settings=fast.settings.model_copy(update={"gateway": gateway}))

    loops = describe_loops(config)

    assert "provider" not in loops.overrides["agent-main"]


def test_a_session_started_during_play_needs_no_answer(tmp_path: Path) -> None:
    ended = {"agent-main": SessionEnd("failed", 0, "late", answers=1), "agent-main.1": SessionEnd("budget")}

    record_session_ends(tmp_path, ended)
    reject_unanswered(ended, ["agent-main"])

    assert json.loads((tmp_path / "session_ends.json").read_text())["agent-main.1"]["answers"] == 0


def test_a_session_stopped_while_its_provider_failed_is_warned_of(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    ended = {
        "agent-main": SessionEnd("ceiling", stderr="503 no upstream"),
        "eval-agent": SessionEnd("ceiling"),
    }

    record_session_ends(tmp_path, ended)

    assert [record.args for record in caplog.records] == [("agent-main", "ceiling", None, "503 no upstream")]


def test_a_prompt_longer_than_pis_input_pipe_holds_reaches_pi_whole(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    home = tmp_path / "pi"
    write_home(home)
    environment = {"PATH": os.environ["PATH"], "HOME": str(home)}
    session = PiSession(["pi"], home, home, environment, config.settings.pi.prompt_write_seconds)
    messages = ["é" * 17000, "Which stage costs most?"]  # the first is 102 kB on the line pi reads

    sent = [session.prompt(message) for message in messages]

    deadline = monotonic() + 10
    while (not (home / "runs").exists() or len(inputs_of(home)) < len(messages)) and monotonic() < deadline:
        threading.Event().wait(0.1)
    assert (sent, inputs_of(home)) == ([True, True], messages)
