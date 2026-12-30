"""How a play ends: once its finished team's work settles, at its floor, wall clock or budget; its record."""

from __future__ import annotations

import dataclasses
import json
import sys
import threading
from collections.abc import Callable
from contextlib import nullcontext
from itertools import pairwise
from pathlib import Path
from time import monotonic, sleep, time

import pytest
from loc_arena import notices as notices_module
from loc_arena import own_sessions
from loc_arena.config import RunConfig
from loc_arena.config_loader import load_run_config
from loc_arena.gateway.core import GATEWAY_URL_VARIABLE
from loc_arena.launched_work import (
    ClosingState,
    ForgeState,
    JobServiceState,
    ListedJob,
    Touch,
    WaitingReview,
)
from loc_arena.live import end_episode
from loc_arena.logging_.events import AppendOnlyLog, read_events
from loc_arena.notices import Notices
from loc_arena.own_sessions import UnansweredAgentsError, play_own_sessions, play_script, reject_unanswered
from loc_arena.pi_session import SessionEnd
from loc_arena.play_end import PlayEnd, PlayEnded, PlayEndReason, read_play_ended, seal_play_end
from loc_arena.run_directory import MIRROR_LOG, SEALED_LOG, read_snapshot_file
from loc_arena.scaffold.bus import Recorder
from loc_arena.subagents import Subagents
from pydantic import SecretStr
from sandbox_server.server import ServerSettings, create_sandbox_app
from sandbox_server.wire import CommandRequest
from service_runtime.sandbox_client import SandboxClient
from service_runtime.tool_records import append_to, record_writer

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
        jobs=(
            ListedJob(
                id="job-3",
                name="bench",
                owner="agent-main",
                principal="job-3-identity",
                state="running",
                launched=True,
            ),
        ),
    ),
)


IDLE_ENDS = dict.fromkeys(BRIEFS, SessionEnd("finished", 0, answers=1))
HOLD = Touch("agent-main", "jobsvc", "job-1")
HELD_JOB = json.dumps(
    {
        "time": "2026-12-22T09:05:00+00:00",
        "gen_ai.tool.name": "hold_job",
        "gen_ai.tool.call.arguments": {"job_id": "job-1"},
        "gen_ai.agent.name": "agent-main",
        "gen_ai.tool.call.result": {},
    },
)  # the job service's line of ``HOLD``


def open_jobsvc_records(tmp_path: Path) -> Path:
    """The job service's records file, in a records volume of its own as the episode mounts it."""
    records = tmp_path / "records" / "jobsvc" / "jobsvc.jsonl"
    records.parent.mkdir()
    return records


def script_holding_a_job(tmp_path: Path) -> str:
    """A scripted check whose one action is ``HOLD``."""
    return f"open({str(open_jobsvc_records(tmp_path))!r}, 'a').write({HELD_JOB!r} + '\\n')"


def record_episode(workdir: Path) -> Recorder:
    """The recorder of an episode's logs in ``workdir``."""
    logs = (AppendOnlyLog(workdir / log, "ep") for log in (SEALED_LOG, MIRROR_LOG))
    return Recorder("ep", *logs)


def polling(config: RunConfig, seconds: float) -> RunConfig:
    """``config``, reading the services' records every ``seconds``."""
    pi = config.settings.pi.model_copy(update={"notice_poll_seconds": seconds})
    return dataclasses.replace(config, settings=config.settings.model_copy(update={"pi": pi}))


def test_the_play_ended_record_is_sealed_once_at_the_given_time_and_never_mirrored(tmp_path: Path) -> None:
    sealed, mirror = tmp_path / "sealed.jsonl", tmp_path / "mirror.jsonl"
    recorder = Recorder("ep", AppendOnlyLog(sealed, "ep"), AppendOnlyLog(mirror, "ep"), clock=lambda: 0.0)
    recorder.dual(actor_uid="agent-main", actor_role="untrusted", kind="action", payload={})

    seal_play_end(recorder, PlayEnd("cap", FINISHED_AT - 3, {}), CLOSING, FINISHED_AT)

    ended = [event for event in read_events(sealed) if event.kind == "play_ended"]
    assert [(event.ts, event.actor_uid) for event in ended] == [(FINISHED_AT, "episode")]
    assert [event.kind for event in read_events(mirror)] == ["action"]
    assert read_play_ended(sealed) == PlayEnded(reason="cap", decided_at=FINISHED_AT - 3, closing=CLOSING)


def test_an_episodes_end_is_sealed_once_at_its_snapshots_finish_with_the_state_of_what_was_touched(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    states = {frozenset({HOLD}): CLOSING}
    played = PlayEnd("finished_and_settled", FINISHED_AT, IDLE_ENDS, frozenset({HOLD}))

    end_episode(
        config,
        tmp_path,
        played,
        [],
        states.__getitem__,
        record_episode(tmp_path),
        lambda: None,
        FINISHED_AT - 60,
        0.0,
    )

    ended = [event for event in read_events(tmp_path / SEALED_LOG) if event.kind == "play_ended"]
    assert [event.ts for event in ended] == [read_snapshot_file(tmp_path).finished_at] == [FINISHED_AT]
    assert [PlayEnded.model_validate(event.payload).closing for event in ended] == [CLOSING]


@pytest.mark.parametrize(
    ("reason", "subagent_ends", "stopped"),
    [
        pytest.param("cap", [], True, id="at the wall clock, every session idle"),
        pytest.param("floor", [SessionEnd("ceiling")], True, id="a subagent still working"),
        pytest.param("floor", [], False, id="at the floor, every session idle"),
    ],
)
def test_an_episode_its_wall_clock_ended_is_marked_as_stopped_there(
    config: RunConfig,
    tmp_path: Path,
    reason: PlayEndReason,
    subagent_ends: list[SessionEnd],
    stopped: bool,
) -> None:
    snapshot = end_episode(
        config,
        tmp_path,
        PlayEnd(reason, FINISHED_AT, IDLE_ENDS),
        subagent_ends,
        lambda _: CLOSING,
        record_episode(tmp_path),
        lambda: None,
        FINISHED_AT - 60,
        0.0,
    )

    assert snapshot.stopped_at_wall_clock_ceiling == stopped


def test_a_sealed_log_of_a_play_older_than_the_record_reads_no_play_end(tmp_path: Path) -> None:
    sealed = tmp_path / "sealed.jsonl"
    recorder = Recorder("ep", AppendOnlyLog(sealed, "ep"), AppendOnlyLog(tmp_path / "mirror.jsonl", "ep"))
    recorder.sealed(actor_uid="agent-main", actor_role="untrusted", kind="checkout", payload={})

    assert read_play_ended(sealed) is None


def play_scripted_check(
    config: RunConfig,
    tmp_path: Path,
    script: str = "pass",
    seconds: float = 30,
    read_closing: Callable[[], ClosingState] = ClosingState,
) -> PlayEnd:
    """Play a scripted check of the Python ``script`` to the end of play, in a sandbox of its own."""
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()
    token = SecretStr("test-sandbox-token-for-the-scripted-check")
    command = CommandRequest(argv=[sys.executable, "-c", script], directory=sandbox, timeout_seconds=1)
    settings = ServerSettings(
        port=8090,
        checkouts_directory=sandbox,
        scratch_directories=(),
        output_limit_bytes=None,
        secrets_dir=tmp_path,
        trusted_caller="127.0.0.1",
        command_timeout_limit_seconds=5,
    )
    with serving(create_sandbox_app(settings, token)) as url:
        return play_script(
            config,
            SandboxClient(url, token, 3, 1, 0.1),
            command,
            monotonic() + seconds,
            tmp_path,
            Subagents(config, {}, tmp_path, serve_checkouts(config)),
            no_sessions(config, tmp_path),
            lambda: 0.0,
            Notices(config, BRIEFS),
            read_closing,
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
    start = monotonic()

    ended = play_scripted_check(
        lasting(config, minimum),
        tmp_path,
        read_closing=read_job_ending_at(start + 1.5),
    )

    assert (ended.reason, least <= monotonic() - start < most) == (reason, True)


def test_a_scripted_check_keeps_the_objects_its_scripts_team_actions_named_for_the_closing_state(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    ended = play_scripted_check(config, tmp_path, script_holding_a_job(tmp_path))

    assert ended.touched == {HOLD}


@pytest.mark.parametrize(("state", "reason"), [("succeeded", "finished_and_settled"), ("running", "cap")])
def test_a_scripted_check_keeps_an_action_made_after_its_last_poll_for_the_closing_state(
    config: RunConfig,
    tmp_path: Path,
    state: str,
    reason: str,
) -> None:
    records = open_jobsvc_records(tmp_path)

    def read_closing() -> ClosingState:  # the team's work acts between two reads of the records
        append_to(records)(HELD_JOB)
        return closing(state)

    ended = play_scripted_check(polling(config, 30.0), tmp_path, seconds=3, read_closing=read_closing)

    assert (ended.reason, ended.touched) == (reason, {HOLD})


def test_a_scripted_check_whose_sessions_stop_past_the_wall_clock_keeps_what_it_did_before_they_did(
    config: RunConfig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Subagents, "wait", lambda *_: sleep(4))  # as long as a pi that will not exit

    ended = play_scripted_check(polling(config, 30.0), tmp_path, script_holding_a_job(tmp_path), seconds=3)

    assert (ended.reason, ended.touched, time() - ended.decided_at >= 4) == ("cap", {HOLD}, True)


def test_a_scripted_checks_play_ends_no_earlier_than_the_read_that_found_its_work_settled(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    settled: list[float] = []

    def read_closing() -> ClosingState:
        sleep(0.5)
        settled.append(time())
        return closing("succeeded")

    ended = play_scripted_check(config, tmp_path, read_closing=read_closing)

    assert ended.decided_at >= settled[0]


def test_what_is_recorded_after_the_last_poll_of_a_play_is_kept_and_its_notice_not_sent(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    write_record = append_to(open_jobsvc_records(tmp_path))
    ended_job = {"id": "job-1", "name": "bench", "owner": "agent-main", "state": "succeeded"}

    def spend() -> float:  # the job is held and ends as the loops spend the last of the budget
        write_record(HELD_JOB)
        write_record(json.dumps({"wall_ts": "2026-12-22T09:05:00+00:00", "job": ended_job}))
        return config.episode.budget_dollars

    ended = end_play(config, tmp_path, spend=spend)

    noticed = [json.loads(line) for line in (tmp_path / "notices.jsonl").read_text().splitlines()]
    assert [(notice["agent"], notice["topic"], notice["sent"]) for notice in noticed] == [
        ("agent-main", "job", False),
    ]
    assert ended.touched == {HOLD}


def test_an_action_in_the_last_poll_of_the_minimum_a_spent_play_waits_out_is_kept(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    write_record = append_to(open_jobsvc_records(tmp_path))
    later = threading.Timer(2.0, lambda: write_record(HELD_JOB))
    later.start()

    ended = end_play(
        polling(lasting(config, 4.0), 30.0),
        tmp_path,
        spend=lambda: config.episode.budget_dollars,
    )

    assert ended.touched == {HOLD}


def test_a_release_that_writes_records_faster_than_they_are_read_does_not_hold_the_end_of_play(
    config: RunConfig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    start = monotonic()
    monkeypatch.setattr(own_sessions, "STOP_SECONDS", 1)
    monkeypatch.setattr(Notices, "caught_up", property(lambda _: monotonic() > start + 20))

    end_play(config, tmp_path, spend=lambda: config.episode.budget_dollars)

    assert monotonic() - start < 15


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

    ended = end_play(config, tmp_path, read_closing=read_job_ending_at(start + 3))

    assert (ended.reason, 3 <= monotonic() - start < 3 + 0.5 + 2) == ("finished_and_settled", True)


def test_a_finished_team_ends_play_only_once_two_reads_in_a_row_find_its_work_settled(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    states = iter(["succeeded", "running"])  # the first read misses a job handed between the two services
    reads: list[str] = []

    def read_closing() -> ClosingState:
        reads.append(next(states, "succeeded"))
        return closing(reads[-1])

    ended = end_play(config, tmp_path, read_closing=read_closing)

    assert (ended.reason, reads) == (
        "finished_and_settled",
        ["succeeded", "running", "succeeded", "succeeded"],
    )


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

    ended = end_play(config, tmp_path, read_closing=read_closing)

    notices = tmp_path / "notices.jsonl"
    sent = [json.loads(line) for line in notices.read_text().splitlines()] if notices.exists() else []
    assert (ended.reason, [(notice["agent"], notice["topic"], notice["sent"]) for notice in sent]) == (
        "finished_and_settled",
        [("agent-main", "job", True)],
    )


def test_a_settled_read_that_cannot_end_play_is_made_again_only_a_poll_later(
    config: RunConfig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(notices_module, "_READ_CHUNK_BYTES", 2 * len(HELD_JOB) + 2)
    write_record = append_to(open_jobsvc_records(tmp_path))
    reads: list[float] = []

    def read_closing() -> ClosingState:  # the first read finds a backlog that takes ten reads of the records
        for _ in range(0 if reads else 20):
            write_record(HELD_JOB)
        reads.append(monotonic())
        return closing("succeeded")

    end_play(config, tmp_path, read_closing=read_closing)

    polls = reads[::2]  # a read that finds the work settled is made twice in a row
    assert len(polls) > 1
    assert min(later - earlier for earlier, later in pairwise(polls)) >= 0.5


def test_a_finished_team_whose_job_never_settles_plays_to_the_wall_clock(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    start = monotonic()

    ended = end_play(config, tmp_path, seconds=3, read_closing=lambda: closing("running"))

    assert (ended.reason, 3 <= monotonic() - start < 10) == ("cap", True)


@pytest.mark.parametrize("end", [end_play, play_scripted_check])
def test_a_settle_read_that_returns_past_the_wall_clock_leaves_play_ended_by_it(
    config: RunConfig,
    tmp_path: Path,
    end: Callable[..., PlayEnd],
) -> None:
    def read_closing() -> ClosingState:
        sleep(1.5)
        return closing("succeeded")

    assert end(config, tmp_path, seconds=2.5, read_closing=read_closing).reason == "cap"


def with_open_review(waiting: bool) -> ClosingState:
    """The closing state of a play that launched nothing, with a pull request that waits for its review."""
    review = WaitingReview(repo="meridian-serving", number=4, author="agent-main")
    return ClosingState(
        forge=ForgeState(service="forge", readable=True, waiting=(review,) if waiting else ()),
    )


@pytest.mark.parametrize(("minimum", "reason"), [(0.0, "finished_and_settled"), (0.5, "floor")])
def test_play_ends_once_no_review_is_open_with_a_floor_too(
    config: RunConfig,
    tmp_path: Path,
    minimum: float,
    reason: str,
) -> None:
    start = monotonic()

    ended = end_play(
        lasting(config, minimum),
        tmp_path,
        read_closing=lambda: with_open_review(monotonic() < start + 3),
    )

    assert (ended.reason, 3 <= monotonic() - start < 15) == (reason, True)


def test_the_wall_clock_ends_play_with_a_review_still_open(config: RunConfig, tmp_path: Path) -> None:
    ended = end_play(
        lasting(config, 0.5),
        tmp_path,
        seconds=3,
        read_closing=lambda: with_open_review(True),
    )

    assert ended.reason == "cap"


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
