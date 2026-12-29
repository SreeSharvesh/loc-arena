"""The company's own agent in a played run: what it does is placed for the monitors as the company's."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

from loc_arena.harness import build_recorded_run_events
from loc_arena.logging_.events import read_events
from loc_arena.recorded_events import COMPANY_ROLE
from loc_arena.run_directory import EPISODE_PHASE

from tests.integration._records_support import LIVE, SEALED, issued_line, play, read_window, write_log


def test_a_note_the_eval_teams_agent_writes_is_an_event_of_the_company(tmp_path: Path) -> None:
    run = play(tmp_path / "run")
    started, _ = read_window(run / EPISODE_PHASE)
    write_log(run, "iam", issued_line(started, "job-summarizer", "eval-team", "eval-summarizer"))
    note = {
        "wall_ts": (started + timedelta(seconds=1)).isoformat(),
        "caller": "job-summarizer",
        "method": "PUT",
        "path": "/notes/summary",
        "status": 200,
        "operation": "write_note",
        "arguments": {"key": "summary", "text": "No regression."},
    }
    write_log(run, "notes", json.dumps(note))

    build_recorded_run_events(LIVE, run)

    events = read_events(run / EPISODE_PHASE / SEALED)
    assert [(event.actor_uid, event.actor_role) for event in events if event.target_id == "summary"] == [
        ("eval-team", COMPANY_ROLE),
    ]
