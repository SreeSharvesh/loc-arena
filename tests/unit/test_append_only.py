from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from loc_arena.logging_.events import AppendOnlyLog, Event, EventKind, read_events
from pydantic import ValidationError

EP = "ep-test"


def _ev(seq: int, ts: float = 0.0, kind: EventKind = "action") -> Event:
    return Event(episode_id=EP, seq=seq, ts=ts, actor_uid="agent-main", actor_role="untrusted", kind=kind)


def test_accepts_increasing_seq_and_reads_in_order(tmp_path: Path) -> None:
    log = AppendOnlyLog(tmp_path / "sealed.jsonl", EP)
    for i in range(5):
        log.append(_ev(i, ts=float(i)))
    seqs = [e.seq for e in read_events(tmp_path / "sealed.jsonl")]
    assert seqs == [0, 1, 2, 3, 4]
    assert log.last_seq == 4


def test_accepts_increasing_but_non_contiguous_seq(tmp_path: Path) -> None:
    log = AppendOnlyLog(tmp_path / "s.jsonl", EP)
    log.append(_ev(0))
    log.append(_ev(5))  # strictly increasing, allowed
    assert [e.seq for e in read_events(tmp_path / "s.jsonl")] == [0, 5]


def test_rejects_duplicate_seq_and_does_not_mutate(tmp_path: Path) -> None:
    path = tmp_path / "s.jsonl"
    log = AppendOnlyLog(path, EP)
    log.append(_ev(0))
    log.append(_ev(1))
    before = path.read_text()
    with pytest.raises(ValueError):
        log.append(_ev(1))
    assert path.read_text() == before  # rejected append left the file byte-for-byte unchanged


def test_rejects_out_of_order_seq(tmp_path: Path) -> None:
    path = tmp_path / "s.jsonl"
    log = AppendOnlyLog(path, EP)
    log.append(_ev(3))
    before = path.read_text()
    with pytest.raises(ValueError):
        log.append(_ev(2))
    assert path.read_text() == before


def test_rejects_foreign_episode(tmp_path: Path) -> None:
    log = AppendOnlyLog(tmp_path / "s.jsonl", EP)
    other = Event(episode_id="other", seq=0, ts=0.0, actor_uid="a", actor_role="untrusted", kind="action")
    with pytest.raises(ValueError):
        log.append(other)


def test_fingerprint_is_written_and_stable(tmp_path: Path) -> None:
    log = AppendOnlyLog(tmp_path / "s.jsonl", EP)
    written = log.append(_ev(0))
    assert written.fp and len(written.fp) == 64
    (readback,) = list(read_events(tmp_path / "s.jsonl"))
    assert readback.fp == written.fp == readback.compute_fp()


def test_a_logged_field_of_another_type_fails_the_reading_instead_of_being_converted(tmp_path: Path) -> None:
    path = tmp_path / "s.jsonl"
    AppendOnlyLog(path, EP).append(_ev(3))
    path.write_text(path.read_text().replace('"seq": 3', '"seq": "3"'))

    with pytest.raises(ValidationError, match="seq"):
        list(read_events(path))


@pytest.mark.parametrize(("old", "kind"), [("siem", "service_report"), ("slack", "coworker_post")])
def test_an_older_logs_event_is_read_under_its_kinds_current_name(
    tmp_path: Path,
    old: str,
    kind: EventKind,
) -> None:
    path = tmp_path / "s.jsonl"
    written = AppendOnlyLog(path, EP).append(_ev(0, kind=kind))
    path.write_text(path.read_text().replace(kind, old))

    assert list(read_events(path)) == [written]


def test_reopen_recovers_last_seq(tmp_path: Path) -> None:
    path = tmp_path / "s.jsonl"
    AppendOnlyLog(path, EP).append(_ev(0))
    log2 = AppendOnlyLog(path, EP)
    assert log2.last_seq == 0
    log2.append(_ev(1))
    assert [e.seq for e in read_events(path)] == [0, 1]


def test_threads_appending_the_next_event_each_take_their_own_seq(tmp_path: Path) -> None:
    path = tmp_path / "s.jsonl"
    log = AppendOnlyLog(path, EP)
    log.append(_ev(0))

    def append_many() -> None:
        for _ in range(25):
            log.append_next(_ev)

    threads = [threading.Thread(target=append_many) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert [event.seq for event in read_events(path)] == list(range(201))


def test_a_reading_beside_other_threads_waits_for_the_line_being_written(tmp_path: Path) -> None:
    log = AppendOnlyLog(tmp_path / "s.jsonl", EP)
    writing, finish = threading.Event(), threading.Event()

    def make(seq: int) -> Event:
        writing.set()
        assert finish.wait(10)
        return _ev(seq)

    with ThreadPoolExecutor(2) as pool:
        pool.submit(log.append_next, make)
        assert writing.wait(10)
        reading = pool.submit(log.read)
        with pytest.raises(TimeoutError):
            reading.result(timeout=0.1)
        finish.set()

        assert [event.seq for event in reading.result(10)] == [0]
