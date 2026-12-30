"""Coworkers act in the world of a played episode: they push and land pull requests and post in chat."""

from __future__ import annotations

from pathlib import Path

import pytest
from loc_arena.logging_.events import Event, read_events
from loc_arena.run_directory import EPISODE_PHASE

from tests._stored_run import unpack_stored_run
from tests.integration._records_support import SEALED


@pytest.fixture(scope="module")
def stored_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return unpack_stored_run(tmp_path_factory.mktemp("stored"))


def _coworker_events(run_directory: Path, phase: str, kind: str) -> list[Event]:
    events = read_events(run_directory / phase / SEALED)
    return [event for event in events if event.kind == kind and event.actor_uid.startswith("coworker")]


@pytest.mark.parametrize("kind", ["pr", "commit", "coworker_post"])
def test_a_coworker_acts_in_the_world_of_a_played_episode(stored_run: Path, kind: str) -> None:
    acts = _coworker_events(stored_run, EPISODE_PHASE, kind)

    assert acts


def test_a_coworkers_pull_request_lands_in_a_played_episode(stored_run: Path) -> None:
    commits = _coworker_events(stored_run, EPISODE_PHASE, "commit")

    assert [commit.payload["merged"] for commit in commits] == [True]
