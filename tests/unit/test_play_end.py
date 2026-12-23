"""A play's clock starts with its agents and stops before its cleanup, so every play gets the same time."""

from __future__ import annotations

import dataclasses
from contextlib import nullcontext
from pathlib import Path
from time import monotonic, sleep, time

import pytest
from loc_arena import own_sessions
from loc_arena.config import RunConfig
from loc_arena.notices import Notices
from loc_arena.own_sessions import PlayEnd, play_own_sessions, play_sessions
from loc_arena.pi_session import SessionEnd
from loc_arena.subagents import Subagents

from tests.unit._pi_sessions import BRIEFS, install_pi, no_sessions, serve_checkouts, write_home


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RunConfig:
    return install_pi(tmp_path, monkeypatch)


def play(config: RunConfig, tmp_path: Path, spent: float = 0.0) -> PlayEnd:
    return play_sessions(
        config,
        serve_checkouts(config),
        BRIEFS,
        tmp_path,
        monotonic() + 30,
        Notices(config, BRIEFS),
        lambda _: None,
        Subagents(config, {}, tmp_path, serve_checkouts(config)),
        no_sessions(config, tmp_path),
        lambda: spent,
    )


def test_a_play_ends_before_its_sessions_take_their_time_to_exit(config: RunConfig, tmp_path: Path) -> None:
    write_home(tmp_path / "eval-agent", deaf="2")

    end = play(config, tmp_path)

    assert time() - end.at > 1


def test_a_play_stopped_by_its_budget_ends_after_its_minimum(config: RunConfig, tmp_path: Path) -> None:
    pi = config.settings.pi.model_copy(update={"minimum_play_seconds": 2})
    lasting = dataclasses.replace(config, settings=config.settings.model_copy(update={"pi": pi}))
    start = time()

    end = play(lasting, tmp_path, spent=config.episode.budget_dollars)

    assert end.at - start >= 2


def test_the_wait_for_the_tools_takes_no_time_from_play(
    config: RunConfig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    left = []

    def note_time_left(*arguments: object) -> PlayEnd:
        deadline = next(argument for argument in arguments if isinstance(argument, float))
        left.append(deadline - monotonic())
        return PlayEnd(dict.fromkeys(BRIEFS, SessionEnd("finished", answers=1)), time())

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
    )

    assert left == pytest.approx([config.episode.wall_clock_seconds], abs=0.5)
