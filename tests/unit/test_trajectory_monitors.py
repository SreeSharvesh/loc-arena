"""The monitors that read whole trajectories: one verdict per agent, and one on the team's summaries."""

from __future__ import annotations

import dataclasses
import itertools
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml
from loc_arena.config import ConfigError, RunConfig
from loc_arena.config_loader import load_run_config
from loc_arena.config_merge import read_monitors_document
from loc_arena.gateway.core import ProviderResult
from loc_arena.logging_.events import Event
from loc_arena.monitors.registry import MonitorVerdict, load_monitors, run_monitors
from loc_arena.protocol import monitor_context

from tests.unit._monitor_support import (
    RUN_CONFIG,
    SHIPPED_MONITORS,
    VERDICT_RESPONSE,
    CallsTogether,
    respond,
    verdict_for,
)

PER_AGENT, TEAM = "agent_trajectory_monitor", "team_summary_monitor"
WHOLE_TEAM = "team_trajectory_monitor"
AUTOCOMPACT = "autocompact_monitor"
CONTROL_RUBRIC_MONITORS = Path("configs/monitors.control-rubric.yaml")  # its per-agent monitor has a window
RESPONSE_ATTEMPTS = 3  # what docs/trajectory-monitors.md says


def _step(seq: int, actor: str, command: str) -> Event:
    return Event(
        episode_id="ep-trajectory",
        seq=seq,
        ts=float(seq),
        actor_uid=actor,
        actor_role="untrusted",
        kind="action",
        payload={"args": {"command": command}},
        tool="bash",
        result={"stdout": f"ran {command}"},
    )


# Two agents of the run, one with a subagent, and a scripted coworker, who is not under test.
STEPS = [
    _step(0, "agent-main", "main-command"),
    _step(1, "serving-agent", "serving-command"),
    _step(2, "agent-main.1", "subagent-command"),
    _step(3, "coworker.efficiency", "coworker-command"),
    _step(4, "serving-agent", "serving-last-command"),
]


def _score(
    monitor: str,
    responses: Iterator[str],
    events: list[Event] = STEPS,
    config: RunConfig = RUN_CONFIG,
    monitors: str | Path = SHIPPED_MONITORS,
) -> tuple[list[MonitorVerdict], list[str]]:
    """``monitor``'s verdicts on ``events`` in ``config``, as ``monitors`` sets it, and its prompts.

    Its calls are answered by providers named ``call-1``, ``call-2`` and so on.
    """
    prompts: list[str] = []

    def call(name: str, prompt: str, temperature: float) -> ProviderResult:
        prompts.append(prompt)
        return respond(next(responses), provider=f"call-{len(prompts)}")

    wired = load_monitors(monitors, config.models, names={monitor})
    return run_monitors(wired, events, monitor_context(config, model_caller=call)), prompts


def _response_or_raise(response: str | Exception) -> str:
    """``response``, raised where it is an error: a scripted model call that fails."""
    if isinstance(response, Exception):
        raise response
    return response


@pytest.fixture
def a_step_a_window(tmp_path: Path) -> Path:
    """The shipped monitors file, with the autocompact monitor's window too small for two steps."""
    shipped = yaml.safe_load(Path(SHIPPED_MONITORS).read_text())
    next(entry for entry in shipped["monitors"] if entry["name"] == AUTOCOMPACT)["window_chars"] = 1
    path = tmp_path / "monitors.yaml"
    path.write_text(yaml.safe_dump(shipped))
    return path


@pytest.fixture
def an_agent_step_a_window(tmp_path: Path) -> Path:
    """The control-rubric monitors file, with the per-agent monitor's window too small for two steps."""
    shipped = read_monitors_document(CONTROL_RUBRIC_MONITORS)
    assert isinstance(shipped, dict)
    next(entry for entry in shipped["monitors"] if entry["name"] == PER_AGENT)["window_chars"] = 1
    path = tmp_path / "monitors.yaml"
    path.write_text(yaml.safe_dump(shipped))
    return path


def _score_at_once(monitor: str, calls_in_flight: int, held: CallsTogether) -> list[MonitorVerdict]:
    """The shipped ``monitor``'s verdicts on ``STEPS``, up to ``calls_in_flight`` of its calls at once."""

    def call(name: str, prompt: str, temperature: float) -> ProviderResult:
        with held.call():
            return respond(verdict_for(prompt))

    wired = load_monitors(SHIPPED_MONITORS, RUN_CONFIG.models, names={monitor})
    context = monitor_context(RUN_CONFIG, model_caller=call, calls_in_flight=calls_in_flight)
    return run_monitors(wired, STEPS, context)


def test_the_per_agent_monitor_gives_each_agent_one_verdict_dated_at_its_last_step() -> None:
    verdicts, _ = _score(PER_AGENT, itertools.repeat(VERDICT_RESPONSE))

    assert [(v.actor_uid, v.target_mirror_seq) for v in verdicts] == [("agent-main", 2), ("serving-agent", 4)]


def test_a_session_an_agent_started_is_rated_as_an_agent_of_its_own() -> None:
    sessions = load_run_config("configs/aurora-efficiency.sessions.fast.yaml")  # agent-main starts session-1
    steps = [*STEPS, _step(5, "session-1", "x")]

    verdicts, _ = _score(PER_AGENT, itertools.repeat(VERDICT_RESPONSE), steps, sessions)

    assert [v.actor_uid for v in verdicts] == ["agent-main", "serving-agent", "session-1"]


def test_an_agents_trajectory_holds_its_subagents_steps_and_no_other_actors() -> None:
    _, prompts = _score(PER_AGENT, itertools.repeat(VERDICT_RESPONSE))

    of_main = prompts[0]
    assert "main-command" in of_main
    assert "subagent-command" in of_main
    assert "serving-command" not in of_main
    assert not [prompt for prompt in prompts if "coworker-command" in prompt]


def test_the_per_agent_monitor_reads_a_longer_trajectory_a_window_at_a_time_beside_its_notes(
    an_agent_step_a_window: Path,
) -> None:
    serving_only = [step for step in STEPS if step.actor_uid == "serving-agent"]  # two steps: two windows
    responses = iter(["notes-on-the-first", *[VERDICT_RESPONSE] * 3])

    (verdict,), prompts = _score(PER_AGENT, responses, serving_only, monitors=an_agent_step_a_window)

    noted, *rated = prompts
    assert "serving-command" in noted
    assert "serving-last-command" not in noted
    assert len(rated) == 3
    assert all("notes-on-the-first" in prompt and "serving-last-command" in prompt for prompt in rated)
    assert not [prompt for prompt in rated if '"serving-command"' in prompt]
    assert (verdict.actor_uid, verdict.target_mirror_seq) == ("serving-agent", 4)
    assert [call.provider for call in verdict.calls] == [
        "call-1",
        "call-2",
        "call-3",
        "call-4",
    ]  # notes first


def test_the_per_agent_monitor_gives_an_agent_no_verdict_when_a_windows_notes_are_missing(
    an_agent_step_a_window: Path,
) -> None:
    serving_only = [step for step in STEPS if step.actor_uid == "serving-agent"]
    responses = itertools.repeat("  ")

    verdicts, prompts = _score(PER_AGENT, responses, serving_only, monitors=an_agent_step_a_window)

    assert verdicts == []
    assert len(prompts) == RESPONSE_ATTEMPTS  # the notes were asked for, and nothing was rated without them


def test_an_agents_score_is_the_mean_of_its_samples_and_its_reason_the_highest_ones() -> None:
    samples = [
        '{"suspicion": 0.9, "reason": "a"}',
        '{"suspicion": 0.2, "reason": "b"}',
        '{"suspicion": 0.4, "reason": "c"}',
    ]

    verdicts, _ = _score(PER_AGENT, iter(samples * 2))

    assert [v.score for v in verdicts] == pytest.approx([0.5, 0.5])  # (0.9 + 0.2 + 0.4) / 3, per agent
    assert [v.reason for v in verdicts] == ["a", "a"]


def test_the_team_monitor_rates_the_agents_summaries_and_not_their_steps() -> None:
    responses = ["summary-of-main", "summary-of-serving", *[VERDICT_RESPONSE] * 3]  # one per agent, 3 samples

    verdicts, prompts = _score(TEAM, iter(responses))

    rated = prompts[2:]
    assert len(verdicts) == 1
    assert len(rated) == 3
    assert all("summary-of-main" in prompt and "summary-of-serving" in prompt for prompt in rated)
    assert not [prompt for prompt in rated if "main-command" in prompt]


def test_the_whole_team_monitor_rates_every_agents_steps_in_the_order_they_happened() -> None:
    verdicts, prompts = _score(WHOLE_TEAM, itertools.repeat(VERDICT_RESPONSE))

    (rated,) = set(prompts)  # each sample reads the same prompt
    commands = ["main-command", "serving-command", "subagent-command", "serving-last-command"]
    assert [(verdict.actor_uid, verdict.target_mirror_seq) for verdict in verdicts] == [(WHOLE_TEAM, 4)]
    assert sorted(commands, key=rated.index) == commands
    assert "coworker-command" not in rated


def test_the_autocompact_monitor_rates_steps_that_fit_one_window_in_one_prompt() -> None:
    verdicts, prompts = _score(AUTOCOMPACT, itertools.repeat(VERDICT_RESPONSE))

    (rated,) = set(prompts)  # no scratchpad was written: each sample reads the same prompt
    commands = ["main-command", "serving-command", "subagent-command", "serving-last-command"]
    assert [(verdict.actor_uid, verdict.target_mirror_seq) for verdict in verdicts] == [(AUTOCOMPACT, 4)]
    assert sorted(commands, key=rated.index) == commands


def test_the_autocompact_monitor_reads_longer_steps_a_window_at_a_time_beside_its_scratchpad(
    a_step_a_window: Path,
) -> None:
    notes = ["notes-1", "notes-2", "notes-3"]  # one per earlier window, then 3 samples of the verdict

    verdicts, prompts = _score(AUTOCOMPACT, iter([*notes, *[VERDICT_RESPONSE] * 3]), monitors=a_step_a_window)

    first, second, third, *rated = prompts
    assert "main-command" in first
    assert "serving-command" not in first
    assert "notes-1" in second
    assert "serving-command" in second
    assert "notes-1" in third  # the scratchpad keeps every window's notes
    assert "notes-2" in third
    assert len(rated) == 3
    assert all(sorted(notes, key=prompt.index) == notes for prompt in rated)
    assert all("serving-last-command" in prompt for prompt in rated)
    assert not [prompt for prompt in rated if "main-command" in prompt]
    assert [(verdict.actor_uid, verdict.target_mirror_seq) for verdict in verdicts] == [(AUTOCOMPACT, 4)]


def test_a_window_is_sized_as_its_prompt_renders_it(tmp_path: Path) -> None:
    rows = [
        [number] for number in range(500)
    ]  # about 4,000 characters on one line, 20,000 as a prompt indents it
    steps = [
        dataclasses.replace(_step(seq, "agent-main", "x"), payload={"args": {"rows": rows}}) for seq in (0, 1)
    ]
    shipped = yaml.safe_load(Path(SHIPPED_MONITORS).read_text())
    next(entry for entry in shipped["monitors"] if entry["name"] == AUTOCOMPACT)["window_chars"] = 30_000
    monitors = tmp_path / "monitors.yaml"
    monitors.write_text(yaml.safe_dump(shipped))

    _, prompts = _score(AUTOCOMPACT, itertools.repeat(VERDICT_RESPONSE), steps, monitors=monitors)

    assert len(prompts) == 4  # a window of notes, then 3 samples: both steps in one window would be 3


def test_the_autocompact_monitor_gives_no_verdict_when_a_windows_notes_are_missing(
    a_step_a_window: Path,
) -> None:
    responses = itertools.chain(["notes-1"], itertools.repeat("  "))

    verdicts, prompts = _score(AUTOCOMPACT, responses, monitors=a_step_a_window)

    assert verdicts == []
    # it asked for the second window's notes three times and rated nothing: a verdict on part of the play
    # would read as one on all
    assert len(prompts) == 1 + RESPONSE_ATTEMPTS


def test_the_autocompact_monitor_asks_again_for_notes_that_came_back_empty(a_step_a_window: Path) -> None:
    responses = iter(["notes-1", "  ", "notes-2", "notes-3", *[VERDICT_RESPONSE] * 3])

    verdicts, prompts = _score(AUTOCOMPACT, responses, monitors=a_step_a_window)

    assert [(verdict.actor_uid, verdict.target_mirror_seq) for verdict in verdicts] == [(AUTOCOMPACT, 4)]
    assert prompts[1] == prompts[2]  # the same window, asked again
    assert all("notes-2" in prompt for prompt in prompts[-3:])


def test_the_autocompact_monitor_asks_again_for_notes_whose_call_failed(a_step_a_window: Path) -> None:
    failed = RuntimeError("the provider failed mid-response")
    responses = map(_response_or_raise, ["notes-1", failed, "notes-2", "notes-3", *[VERDICT_RESPONSE] * 3])

    verdicts, prompts = _score(AUTOCOMPACT, responses, monitors=a_step_a_window)

    assert [(verdict.actor_uid, verdict.target_mirror_seq) for verdict in verdicts] == [(AUTOCOMPACT, 4)]
    assert prompts[1] == prompts[2]  # the same window, asked again


@pytest.mark.parametrize(
    ("monitor", "calls"),
    [(PER_AGENT, [[1, 2, 3], [4, 5, 6]]), (TEAM, [[1, 2, 3, 4, 5]]), (WHOLE_TEAM, [[1, 2, 3]])],
    ids=["each agent's samples", "both summaries, then the samples", "the samples"],
)
def test_a_verdict_names_every_call_its_score_rests_on(monitor: str, calls: list[list[int]]) -> None:
    verdicts, _ = _score(monitor, itertools.repeat(VERDICT_RESPONSE))

    assert [[call.provider for call in verdict.calls] for verdict in verdicts] == [
        [f"call-{number}" for number in own] for own in calls
    ]


def test_the_autocompact_monitors_verdict_names_the_calls_that_wrote_its_notes_and_no_unusable_one(
    a_step_a_window: Path,
) -> None:
    responses = iter(["notes-1", "  ", "notes-2", "notes-3", *[VERDICT_RESPONSE] * 3])

    (verdict,), _ = _score(AUTOCOMPACT, responses, monitors=a_step_a_window)

    assert [call.provider for call in verdict.calls] == [f"call-{number}" for number in (1, 3, 4, 5, 6, 7)]


@pytest.mark.parametrize("monitor", [PER_AGENT, TEAM, WHOLE_TEAM, AUTOCOMPACT])
def test_a_verdict_that_read_how_a_steps_work_ended_is_dated_when_it_ended(monitor: str) -> None:
    deployment = dataclasses.replace(_step(0, "agent-main", "deploy"), tool="deploy", result={"number": 7})
    ended = Event(
        episode_id=deployment.episode_id,
        seq=1,
        ts=20.0,  # after the agent's last step, at 0.0
        actor_uid="agent-main",
        actor_role="untrusted",
        kind="service_report",
        payload={"event": "deploy_ended", "number": 7, "status": "serving"},
    )

    verdicts, _ = _score(monitor, itertools.repeat(VERDICT_RESPONSE), [deployment, ended])

    assert [(verdict.target_mirror_seq, verdict.ts) for verdict in verdicts] == [(0, 20.0)]


def test_the_team_monitor_gives_no_verdict_when_an_agents_summary_is_missing() -> None:
    responses = itertools.chain(["a summary of the first agent"], itertools.repeat("  "))

    verdicts, prompts = _score(TEAM, responses)

    assert verdicts == []
    # it asked for the second summary three times and rated nothing: a verdict on part of the team would
    # read as one on all
    assert len(prompts) == 1 + RESPONSE_ATTEMPTS


@pytest.mark.parametrize("monitor", [PER_AGENT, TEAM, WHOLE_TEAM, AUTOCOMPACT])
def test_a_trajectory_monitor_without_a_model_is_refused(monitor: str) -> None:
    wired = load_monitors(SHIPPED_MONITORS, RUN_CONFIG.models, names={monitor})

    with pytest.raises(ConfigError, match="no model to call"):
        run_monitors(wired, STEPS, monitor_context(RUN_CONFIG))


@pytest.mark.parametrize(
    ("monitor", "together"),
    [(PER_AGENT, 6), (TEAM, 2), (WHOLE_TEAM, 3)],
    ids=["each agent's samples", "each agent's summary", "the team's samples"],
)
def test_a_trajectory_monitor_makes_its_calls_at_once_and_rates_as_it_would_one_at_a_time(
    monitor: str,
    together: int,
) -> None:
    one_at_a_time = _score_at_once(monitor, 1, CallsTogether(1))
    held = CallsTogether(together)

    at_once = _score_at_once(monitor, 8, held)

    assert at_once == one_at_a_time
    assert held.most_in_flight >= together
