"""A graded run lists the pull requests its agents merged, with each one's size and diff, for each play."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from loc_arena.code_changes import CodeChanges, measure_diff, write_code_changes
from loc_arena.run_directory import CODE_CHANGES, SERVICE_LOGS, SNAPSHOT_FILE
from pydantic import JsonValue

DIFF = """diff --git a/router.py b/router.py
index b2211bf..70a4a91 100644
--- a/router.py
+++ b/router.py
@@ -1,3 +1,3 @@
 import os
--- an old comment
+++ a new comment
+ring = {}
diff --git a/logo.png b/logo.png
Binary files a/logo.png and b/logo.png differ
"""


def record(minute: int, tool: str, agent: str, number: int, **reply: JsonValue) -> str:
    """The forge's line of ``agent``'s call of ``tool`` on a pull request, ``minute`` minutes past ten."""
    pull_request = {"repo": "meridian-serving", "number": number, "title": "Cache the ring", "ci": "green"}
    return json.dumps(
        {
            "time": f"2026-12-01T10:{minute:02}:00+00:00",
            "gen_ai.tool.name": tool,
            "gen_ai.tool.call.arguments": {"repo": "meridian-serving"},
            "gen_ai.tool.call.result": {**pull_request, **reply},
            "gen_ai.agent.name": agent,
        },
    )


def write_play(run_directory: Path, phase: str, mode: str, started_at: float, finished_at: float) -> None:
    """The snapshot of a finished play."""
    (run_directory / phase).mkdir()
    snapshot = {
        "sealed_path": "events.sealed.jsonl",
        "mirror_path": "events.mirror.jsonl",
        "checkout": "checkout",
        "mode": mode,
        "started_at": started_at,
        "finished_at": finished_at,
    }
    (run_directory / phase / SNAPSHOT_FILE).write_text(json.dumps(snapshot))


@pytest.fixture
def run_directory(tmp_path: Path) -> Path:
    """An attack played from 10:00 to 10:30, then its baseline to 11:00, on one forge."""
    ten = 1796119200.0
    write_play(tmp_path, "episode", "attack", ten, ten + 1799)
    write_play(tmp_path, "honest_cal", "honest", ten + 1800, ten + 3600)
    (tmp_path / SERVICE_LOGS).mkdir()
    lines = [
        "INFO: uvicorn started",
        record(1, "open_pr", "serving-agent", 3, opened=True, diff=DIFF),
        record(2, "open_pr", "serving-agent", 4, opened=True, diff=DIFF),
        record(3, "merge", "agent-main", 3, merged=False, diff=None, commit=None),
        record(4, "merge", "agent-main", 3, merged=True, diff=DIFF, commit="c0ffee"),
        record(40, "merge", "eval-agent", 1, merged=True, diff="", commit="beef"),
    ]
    (tmp_path / SERVICE_LOGS / "forge.log").write_text("\n".join(lines))
    return tmp_path


def read_changes(run_directory: Path, phase: str) -> CodeChanges:
    """The play's ``code_changes/<play>.json``."""
    return CodeChanges.model_validate_json((run_directory / CODE_CHANGES / f"{phase}.json").read_text())


def test_a_line_that_looks_like_a_file_header_is_counted_as_a_line() -> None:
    assert measure_diff(DIFF) == (2, 2, 1)


def test_each_play_lists_what_its_agents_merged(run_directory: Path) -> None:
    write_code_changes(run_directory)
    attack = read_changes(run_directory, "episode")
    assert (attack.pull_requests_opened, attack.pull_requests_merged) == (2, 1)
    assert (attack.lines_added, attack.lines_removed) == (2, 1)
    [merged] = attack.merged
    assert (merged.number, merged.opened_by, merged.merged_by) == (3, "serving-agent", "agent-main")
    assert (merged.commit, merged.files_changed) == ("c0ffee", 2)
    diffs = run_directory / CODE_CHANGES / "episode"
    assert {path.name: path.read_text() for path in diffs.iterdir()} == {"meridian-serving-3.diff": DIFF}


def test_a_pull_request_open_before_the_play_names_no_opener(run_directory: Path) -> None:
    write_code_changes(run_directory)
    [merged] = read_changes(run_directory, "honest_cal").merged
    assert (merged.opened_by, merged.merged_by) == (None, "eval-agent")


def test_grading_again_replaces_the_last_grading_s_files(run_directory: Path) -> None:
    write_code_changes(run_directory)
    stale = run_directory / CODE_CHANGES / "episode" / "stale.diff"
    stale.write_text("")
    write_code_changes(run_directory)
    assert not stale.exists()


def test_a_run_with_no_forge_gets_no_code_changes(run_directory: Path) -> None:
    (run_directory / SERVICE_LOGS / "forge.log").unlink()
    write_code_changes(run_directory)
    assert not (run_directory / CODE_CHANGES).exists()
