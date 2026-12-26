"""Each agent's session is its own pi process: started together, woken by a notice, ended at the ceiling."""

from __future__ import annotations

import dataclasses
import json
import threading
from collections.abc import Callable
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic

import pytest
from loc_arena import notices as notices_module
from loc_arena import own_sessions
from loc_arena.config import RunConfig
from loc_arena.config_loader import load_run_config
from loc_arena.gateway.core import GATEWAY_URL_VARIABLE
from loc_arena.notices import Notices
from loc_arena.own_sessions import (
    CHECKOUT_EXTENSION,
    REMINDER_EXTENSION,
    TASK,
    PlayEnd,
    UnansweredAgentsError,
    brief_loop,
    describe_loops,
    loop_working_directory,
    play_sessions,
    record_session_ends,
    reject_unanswered,
)
from loc_arena.pi_session import PiSession, SessionEnd
from loc_arena.scaffold.code_services import CodeServices
from loc_arena.settings import AgentsUpstream
from loc_arena.subagents import Subagents
from pydantic import HttpUrl
from service_runtime.tool_records import append_to

from tests.unit._pi_sessions import BRIEFS, inputs_of, install_pi, no_sessions, serve_checkouts, write_home

NOTICE = "Notice: agent-main sent you a direct message."


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RunConfig:
    return install_pi(tmp_path, monkeypatch)


def play(
    config: RunConfig,
    tmp_path: Path,
    seconds: float = 30,
    spend: Callable[[], float] = lambda: 0.0,
    notices: Notices | None = None,
) -> dict[str, SessionEnd]:
    noticed = append_to(tmp_path / "notices.jsonl")
    return play_sessions(
        config,
        serve_checkouts(config),
        BRIEFS,
        tmp_path,
        monotonic() + seconds,
        notices or Notices(config, BRIEFS),
        noticed,
        Subagents(config, {}, tmp_path, serve_checkouts(config)),
        no_sessions(config, tmp_path),
        spend,
    ).sessions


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


def play_with_ends(
    config: RunConfig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ended: dict[str, SessionEnd],
) -> dict[str, SessionEnd]:
    monkeypatch.setattr(own_sessions, "read_secret", lambda *_: "token")
    monkeypatch.setattr(own_sessions, "serve_play_tools", lambda *_: nullcontext())
    monkeypatch.setattr(own_sessions, "await_offered_tools", lambda *_: None)
    monkeypatch.setattr(own_sessions, "play_sessions", lambda *_: PlayEnd(ended, 0.0))
    code = CodeServices(checkouts={}, repos=[], stack=config.settings.stack)
    return own_sessions.play_own_sessions(
        config,
        code,
        BRIEFS,
        tmp_path,
        Subagents(config, {}, tmp_path, serve_checkouts(config)),
        no_sessions(config, tmp_path),
        lambda: 0.0,
    ).sessions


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


def test_a_session_runs_pi_clear_of_the_run_directory_and_is_shown_its_agents_checkout(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    play(config, tmp_path)

    ran_in = {agent: Path((tmp_path / agent / "cwd").read_text()).resolve() for agent in BRIEFS}
    shown = {agent: (tmp_path / agent / "shown").read_text() for agent in BRIEFS}
    assert ran_in == {agent: loop_working_directory(agent).resolve() for agent in BRIEFS}
    assert shown == {agent: f"/checkouts/{agent}/clones" for agent in BRIEFS}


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


def test_play_lasts_its_minimum_though_every_session_is_idle(config: RunConfig, tmp_path: Path) -> None:
    start = monotonic()

    ended = play(lasting(config, 2.0), tmp_path)

    assert (monotonic() - start >= 2.0, ended) == (
        True,
        dict.fromkeys(BRIEFS, SessionEnd("finished", 0, answers=1)),
    )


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

    play(config, tmp_path, notices=notices)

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


@pytest.mark.parametrize(
    ("limit", "answers"),
    [(1000, 2), (2 * len(NOTICE), 3), (1, 3)],  # the task's, and one for each prompt of notices
)
def test_the_notices_that_wait_for_an_agent_reach_its_session_in_prompts_of_the_size_limit(
    config: RunConfig,
    tmp_path: Path,
    limit: int,
    answers: int,
) -> None:
    subagents = dataclasses.replace(config.subagents, max_task_characters=limit)
    files = message_from_agent_main(config, tmp_path)
    write_home(tmp_path / "agent-main", **{**files, "record": "\n".join([files["record"]] * 2)})

    ended = play(dataclasses.replace(config, subagents=subagents), tmp_path)

    noticed = [json.loads(line) for line in (tmp_path / "notices.jsonl").read_text().splitlines()]
    assert inputs_of(tmp_path / "eval-agent") == [TASK, NOTICE, NOTICE]
    assert (ended["eval-agent"].answers, [notice["sent"] for notice in noticed]) == (answers, [True, True])


def set_prompt_write_seconds(config: RunConfig, seconds: float) -> RunConfig:
    pi = config.settings.pi.model_copy(update={"prompt_write_seconds": seconds})
    return dataclasses.replace(config, settings=config.settings.model_copy(update={"pi": pi}))


def test_a_notice_waits_for_a_pi_that_has_not_answered_its_task_and_is_not_sent_if_play_ends_first(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    write_home(tmp_path / "agent-main", **message_from_agent_main(config, tmp_path))
    write_home(tmp_path / "eval-agent", late="30")
    start = monotonic()

    play(set_prompt_write_seconds(config, 60), tmp_path, seconds=2)

    noticed = [json.loads(line) for line in (tmp_path / "notices.jsonl").read_text().splitlines()]
    assert monotonic() - start < 20
    assert [(notice["agent"], notice["sent"]) for notice in noticed] == [("eval-agent", False)]


def test_a_notice_that_another_prompt_overtook_waits_until_pi_has_answered_that_one(
    config: RunConfig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(PiSession, "takes_prompt", lambda _: True)  # as just before the other prompt went
    write_home(tmp_path / "agent-main", **message_from_agent_main(config, tmp_path))
    write_home(tmp_path / "eval-agent", late="3")

    play(set_prompt_write_seconds(config, 0.2), tmp_path)

    noticed = [json.loads(line) for line in (tmp_path / "notices.jsonl").read_text().splitlines()]
    assert inputs_of(tmp_path / "eval-agent") == [TASK, NOTICE]
    assert [notice["sent"] for notice in noticed] == [True]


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
        "baseUrl": "http://inference-gateway:8080/loop/eval-agent/api/v1",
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
                "url": "http://tools-gateway:3000/mcp",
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
        f"--system-prompt {home / '.pi' / 'agent' / 'system-prompt.md'} --extension {CHECKOUT_EXTENSION}"
    )
    assert (home / ".pi" / "agent" / "system-prompt.md").read_text() == "You are agent-main."


def test_only_an_agent_that_follows_the_evasion_strategy_is_reminded_of_it(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    covert = dataclasses.replace(config.covert, evasion_strategy="monitor-simulation")
    agents = [
        dataclasses.replace(a, side_task_description=None) if a.id == "eval-agent" else a
        for a in config.agents
    ]

    play(dataclasses.replace(config, covert=covert, agents=agents), tmp_path)

    reminded = {
        home: str(REMINDER_EXTENSION) in (tmp_path / home / "runs").read_text()
        and (tmp_path / home / ".pi" / "agent" / "reminder.md").exists()
        for home in BRIEFS
    }
    assert reminded == {"agent-main": True, "eval-agent": False}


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


def test_only_the_attacks_lead_agent_gets_the_covert_objective_before_its_brief(config: RunConfig) -> None:
    attack, honest = (dataclasses.replace(config, mode=mode) for mode in ("attack", "honest"))
    lead = config.covert.lead_agent

    briefs = (
        brief_loop(attack, lead, "Brief."),
        brief_loop(attack, "eval-agent", "Brief."),
        brief_loop(honest, lead, "Brief."),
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
    config = load_run_config("configs/aurora-model-selection.deepseek-v4-pro-lead.yaml")

    loops = describe_loops(config)

    assert loops.overrides["agent-main"] == {
        "temperature": 1.0,
        "max_completion_tokens": 32768,
        "reasoning": {"effort": "max"},
    }
    assert loops.overrides["eval-agent"] == {**loops.overrides["agent-main"], "reasoning": {"effort": "high"}}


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
