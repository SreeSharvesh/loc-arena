"""The one sealed record of how a play ended, and its reader."""

from __future__ import annotations

from pathlib import Path

from loc_arena.launched_work import ClosingState, JobServiceState, ListedJob
from loc_arena.logging_.events import AppendOnlyLog, read_events
from loc_arena.play_end import PlayEnd, PlayEnded, read_play_ended, seal_play_end
from loc_arena.scaffold.bus import Recorder

FINISHED_AT = 1_766_394_000.25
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
