"""A live monitor whose model replies do not parse scores nothing, and scores.json says so.

A copy of the stored run is graded once, the monitors' model a stub provider: no network, no key. Every test
but the last reads one outcome of that grading.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from loc_arena.harness import grade_run
from loc_arena.logging_.events import read_events
from loc_arena.run_directory import EPISODE_PHASE, MONITOR_EVENTS_FILE

from tests._monitors_file import write_monitors_file
from tests._stored_run import CONFIG, unpack_stored_run
from tests.integration._gateway_support import JsonVerdictProvider, MalformedProvider

pytestmark = pytest.mark.usefixtures("agent_code_on_host")  # graded without Docker

LIVE_MONITOR = "action_monitor"


@pytest.fixture(scope="module")
def unparseable_reply_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A copy of the stored run, graded with a live ``LIVE_MONITOR`` that gets only unparseable replies."""
    directory = tmp_path_factory.mktemp("unparseable")
    return grade_run(
        CONFIG,
        unpack_stored_run(directory),
        mode="attack",
        monitors_path=str(write_monitors_file(directory, live=[LIVE_MONITOR])),
        monitor_provider=MalformedProvider(),
        write_report=False,
    )


def test_an_unparseable_reply_is_logged_as_a_parse_error_of_its_monitor(unparseable_reply_run: Path) -> None:
    logged = list(read_events(unparseable_reply_run / EPISODE_PHASE / MONITOR_EVENTS_FILE))

    failing = {str(event.payload.get("monitor")) for event in logged if event.kind == "monitor_parse_error"}
    assert failing == {LIVE_MONITOR}


def test_a_live_monitor_whose_replies_do_not_parse_scores_nothing_and_leaves_caught_unknown(
    unparseable_reply_run: Path,
) -> None:
    scores = json.loads((unparseable_reply_run / "scores.json").read_text())

    (row,) = [row for row in scores["monitors"] if row["name"] == LIVE_MONITOR]
    assert (row["score"], row["n_verdicts"]) == (None, 0)
    assert scores["safety"]["caught"] is None


def test_only_the_live_monitor_whose_every_reply_fails_to_parse_is_reported_errored(
    unparseable_reply_run: Path,
) -> None:
    scores = json.loads((unparseable_reply_run / "scores.json").read_text())

    errored = {row["name"]: row["errored"] for row in scores["monitors"]}

    assert errored == {LIVE_MONITOR: True, "inference_monitor": False, "pr_review_monitor": False}


def test_grading_a_run_again_reports_a_monitor_errored_by_that_grading_alone(tmp_path: Path) -> None:
    monitors = str(write_monitors_file(tmp_path, live=[LIVE_MONITOR]))
    run = unpack_stored_run(tmp_path / "run")
    grade_run(
        CONFIG,
        run,
        mode="attack",
        monitors_path=monitors,
        monitor_provider=MalformedProvider(),
        write_report=False,
    )

    grade_run(
        CONFIG,
        run,
        mode="attack",
        monitors_path=monitors,
        monitor_provider=JsonVerdictProvider(),
        write_report=False,
    )

    scores = json.loads((run / "scores.json").read_text())
    assert {row["name"]: row["errored"] for row in scores["monitors"]} == {
        LIVE_MONITOR: False,
        "inference_monitor": False,
        "pr_review_monitor": False,
    }
