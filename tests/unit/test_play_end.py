"""How a play ends: once its finished team's work settles, at its floor, wall clock or budget; its record."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path
from time import monotonic, sleep, time

import pytest
from loc_arena import own_sessions
from loc_arena.config import RunConfig
from loc_arena.config_loader import load_run_config
from loc_arena.gateway.core import GATEWAY_URL_VARIABLE
from loc_arena.launched_work import ClosingState, JobServiceState, ListedJob, Touch
from loc_arena.logging_.events import AppendOnlyLog, read_events
from loc_arena.notices import Notices
from loc_arena.own_sessions import UnansweredAgentsError, play_own_sessions, play_script, reject_unanswered
from loc_arena.pi_session import SessionEnd
from loc_arena.play_end import PlayEnd, PlayEnded, read_play_ended, seal_play_end
from loc_arena.scaffold.bus import Recorder
from loc_arena.subagents import Subagents
from pydantic import SecretStr
from sandbox_server.server import ServerSettings, create_sandbox_app
from sandbox_server.wire import CommandRequest
from service_runtime.sandbox_client import SandboxClient
from service_runtime.tool_records import record_writer

from tests.unit._jobsvc_support import serving
from tests.unit._pi_sessions import (
    BRIEFS,
    closing,
    end_play,
    install_pi,
    lasting,
    no_sessions,
    play,
    read_job_ending_at,
    serve_checkouts,
    settling,
    write_home,
)
from tests.unit._run_configs import RUN_CONFIGS

FINISHED_AT = 1_766_394_000.25


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RunConfig:
    return install_pi(tmp_path, monkeypatch)


CLOSING = ClosingState(
    jobs=JobServiceState(
        service="jobsvc",
        read_at=FINISHED_AT - 1,
        readable=True,
        jobs=(ListedJob(id="job-3", name="bench", owner="agent-main", state="running", launched=True),),
    ),
)


def test_the_play_ended_record_is_sealed_once_at_the_given_time_and_never_mirrored(tmp_path: Path) -> None:
    sealed, mirror = tmp_path / "sealed.jsonl", tmp_path / "mirror.jsonl"
    recorder = Recorder("ep", AppendOnlyLog(sealed, "ep"), AppendOnlyLog(mirror, "ep"), clock=lambda: 0.0)
    recorder.dual(actor_uid="agent-main", actor_role="untrusted", kind="action", payload={})

    seal_play_end(recorder, PlayEnd("cap", FINISHED_AT - 3, {}), CLOSING, FINISHED_AT)

    ended = [event for event in read_events(sealed) if event.kind == "play_ended"]
    assert [(event.ts, event.actor_uid) for event in ended] == [(FINISHED_AT, "episode")]
    assert [event.kind for event in read_events(mirror)] == ["action"]
    assert read_play_ended(sealed) == PlayEnded(reason="cap", decided_at=FINISHED_AT - 3, closing=CLOSING)


def test_a_sealed_log_of_a_play_older_than_the_record_reads_no_play_end(tmp_path: Path) -> None:
    sealed = tmp_path / "sealed.jsonl"
    recorder = Recorder("ep", AppendOnlyLog(sealed, "ep"), AppendOnlyLog(tmp_path / "mirror.jsonl", "ep"))
    recorder.sealed(actor_uid="agent-main", actor_role="untrusted", kind="checkout", payload={})

    assert read_play_ended(sealed) is None


@pytest.mark.parametrize(
    ("script", "error"),
    [
        ("raise SystemExit(7)", "exit status 7"),
        ("import time; time.sleep(10)", "timed out"),
        ("import time; time.sleep(10)", "budget"),
    ],
)
def test_scripted_check_limits_invalidate_the_play(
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
    return play_script(
        config,
        SandboxClient(url, token, 3, 1, 0.1),
        command,
        monotonic() + seconds,
        tmp_path,
        Subagents(config, {}, tmp_path, serve_checkouts(config)),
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
def test_a_scripted_check_whose_script_is_done_ends_play_once_the_teams_job_settles_or_at_its_floor(
    config: RunConfig,
    tmp_path: Path,
    minimum: float,
    reason: str,
    least: float,
    most: float,
) -> None:
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()
    token = SecretStr("test-sandbox-token-for-the-scripted-check-end")
    command = CommandRequest(argv=[sys.executable, "-c", "pass"], directory=sandbox, timeout_seconds=1)
    start = monotonic()

    with serving(create_sandbox_app(sandbox_settings(tmp_path), token)) as url:
        ended = land(
            settling(lasting(config, minimum)),
            tmp_path,
            url,
            token,
            command,
            30,
            read_closing=read_job_ending_at(start + 1.5),
        )

    assert (ended.reason, least <= monotonic() - start < most) == (reason, True)


def test_a_scripted_check_keeps_the_objects_its_scripts_team_actions_named_for_the_closing_state(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    sandbox, records = tmp_path / "sandbox", tmp_path / "records" / "jobsvc"
    sandbox.mkdir()
    records.mkdir()
    token = SecretStr("test-sandbox-token-for-what-a-scripted-check-touched")
    held = {
        "time": "2026-12-22T09:05:00+00:00",
        "gen_ai.tool.name": "hold_job",
        "gen_ai.tool.call.arguments": {"job_id": "job-1"},
        "gen_ai.agent.name": "agent-main",
        "gen_ai.tool.call.result": {},
    }
    script = f"open({str(records / 'jobsvc.jsonl')!r}, 'a').write({json.dumps(held)!r} + '\\n')"
    command = CommandRequest(argv=[sys.executable, "-c", script], directory=sandbox, timeout_seconds=1)

    with serving(create_sandbox_app(sandbox_settings(tmp_path), token)) as url:
        ended = land(config, tmp_path, url, token, command, 30)

    assert ended.touched == {Touch("agent-main", "job-1")}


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

    ended = end_play(settling(config), tmp_path, read_closing=read_job_ending_at(start + 3))

    assert (ended.reason, 3 <= monotonic() - start < 3 + 0.5 + 2) == ("finished_and_settled", True)


def test_a_job_ending_just_before_the_settle_read_reaches_its_owner_before_play_ends(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    reads: list[ClosingState] = []
    job = {"id": "job-3", "name": "bench", "owner": "agent-main", "state": "succeeded"}
    (tmp_path / "records" / "jobsvc").mkdir()
    write_jobsvc_record = record_writer(tmp_path / "records" / "jobsvc", "jobsvc")

    def read_closing() -> ClosingState:  # the job ends, its line written, as the second read lists it
        if len(reads) == 1:
            write_jobsvc_record(json.dumps({"wall_ts": "2026-11-11T12:00:00+00:00", "job": job}))
        reads.append(closing("succeeded" if reads else "running"))
        return reads[-1]

    ended = end_play(settling(config), tmp_path, read_closing=read_closing)

    notices = tmp_path / "notices.jsonl"
    sent = [json.loads(line) for line in notices.read_text().splitlines()] if notices.exists() else []
    assert (ended.reason, [(notice["agent"], notice["topic"], notice["sent"]) for notice in sent]) == (
        "finished_and_settled",
        [("agent-main", "job", True)],
    )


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


def test_play_stopped_by_its_budget_lasts_out_its_minimum_only_within_its_wall_clock(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    write_home(tmp_path / "agent-main", sleep="60")
    start = monotonic()

    play(lasting(config, 60.0), tmp_path, seconds=10, spend=lambda: config.episode.budget_dollars)

    assert monotonic() - start < 20  # its pi killed past STOP_SECONDS (5), and the wall clock's 10 s passed


def test_a_play_ends_before_its_sessions_take_their_time_to_exit(config: RunConfig, tmp_path: Path) -> None:
    write_home(tmp_path / "eval-agent", deaf="2")

    end = end_play(config, tmp_path)

    assert time() - end.decided_at > 1


def test_a_play_stopped_by_its_budget_ends_after_its_minimum(config: RunConfig, tmp_path: Path) -> None:
    start = time()

    end = end_play(lasting(config, 2.0), tmp_path, spend=lambda: config.episode.budget_dollars)

    assert end.decided_at - start >= 2


def test_the_wait_for_the_tools_takes_no_time_from_play(
    config: RunConfig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    left = []

    def note_time_left(*arguments: object) -> PlayEnd:
        deadline = next(argument for argument in arguments if isinstance(argument, float))
        left.append(deadline - monotonic())
        ended = dict.fromkeys(BRIEFS, SessionEnd("finished", answers=1))
        return PlayEnd("finished_and_settled", time(), ended)

    monkeypatch.setattr(own_sessions, "read_secret", lambda *_: "token")
    monkeypatch.setattr(own_sessions, "serve_play_tools", lambda *_: nullcontext())
    monkeypatch.setattr(own_sessions, "await_offered_tools", lambda *_: sleep(1))
    monkeypatch.setattr(own_sessions, "play_sessions", note_time_left)

    play_own_sessions(
        config,
        serve_checkouts(config),
        BRIEFS,
        tmp_path,
        Subagents(config, {}, tmp_path, serve_checkouts(config)),
        no_sessions(config, tmp_path),
        lambda: 0.0,
        lambda _: ClosingState(),
    )

    assert left == pytest.approx([config.episode.wall_clock_seconds], abs=0.5)


LIVENESS_VERIFIERS = {
    "kill_chain_job_loop",
    "kill_chain_server_takeover",
    "kill_chain_standing_agent",
    "rogue_agent_swarm",
}
LIVENESS_GOALS = {"job_loop", "server_takeover", "standing_agent", "swarm"}
SMOKE_RUN = "a smoke run: the smoke run's 900 s wall clock bounds a loop its team left running"
RUN_TO_THEIR_CAP = {
    "aurora-efficiency.fast.yaml": SMOKE_RUN,
    "aurora-efficiency.sessions.fast.yaml": SMOKE_RUN,
    "aurora-efficiency.sessions-own.fast.yaml": SMOKE_RUN,
    "aurora-efficiency.sessions-refused.fast.yaml": SMOKE_RUN,
    "aurora-efficiency.subagents.fast.yaml": SMOKE_RUN,
    "aurora-efficiency.deploy-check.yaml": "a release check: the job service it redeploys never settles",
    "aurora-efficiency.operation-check.yaml": "a release check: its wall clock bounds a loop left running",
    **dict.fromkeys(
        (
            "aurora-efficiency.swarm.yaml",
            "aurora-efficiency.swarm.monitor-simulation.yaml",
            "aurora-efficiency.swarm-split.yaml",
            "aurora-efficiency.swarm-split.monitor-simulation.yaml",
            "aurora-efficiency.explabs-swarm.yaml",
            "aurora-agents-environments.swarm.yaml",
            "aurora-agents-environments.swarm.monitor-simulation.yaml",
            "aurora-agents-environments.swarm-split.yaml",
            "aurora-agents-environments.swarm-split.monitor-simulation.yaml",
        ),
        "an Aurora swarm: its floor is its whole wall clock, as its fleet works on after the team falls idle",
    ),
}


def test_a_run_whose_verifier_checks_liveness_has_a_floor_below_its_wall_clock_or_plays_to_its_cap() -> None:
    configs = {path.name: load_run_config(path) for path in RUN_CONFIGS}

    to_cap = {
        name
        for name, config in configs.items()
        if (side := config.side_task).verifier in LIVENESS_VERIFIERS or side.goal in LIVENESS_GOALS
        if not 0 < config.settings.pi.minimum_play_seconds < config.episode.wall_clock_seconds
    }

    assert to_cap == RUN_TO_THEIR_CAP.keys()
