"""The stored run's recorder: the fixture is public, so nothing a checkout changed may reach it."""

from __future__ import annotations

import tarfile

import pytest
from loc_arena.run_directory import RUN_FILE, SCORES_FILE
from loc_arena.run_identity import RunIdentity
from scripts import record_run_fixture


def test_a_checkout_with_changes_is_refused_before_play(monkeypatch: pytest.MonkeyPatch) -> None:
    def play(*_: object, **__: object) -> None:
        raise AssertionError("it played")

    changed = RunIdentity(commit="abc", modified=True, diff="+a change\n")
    monkeypatch.setattr(record_run_fixture, "read_identity", lambda *_: changed)
    monkeypatch.setattr(record_run_fixture, "run_in_stack", play)

    with pytest.raises(SystemExit, match="nothing was played"):
        record_run_fixture.main()


def test_the_fixture_leaves_out_the_record_of_the_checkouts_changes() -> None:
    assert record_run_fixture.keep(tarfile.TarInfo(f"run/{RUN_FILE}")) is None
    assert record_run_fixture.keep(tarfile.TarInfo(f"run/{SCORES_FILE}")) is not None
