"""Unit tests run as on a machine that names no certificate bundle of its own, wherever they run."""

from __future__ import annotations

import pytest
from loc_arena.gateway import retries
from loc_arena.machine_roots import ROOTS_VARIABLE

from tests.unit._retry_clock import RetryClock


@pytest.fixture(autouse=True)
def no_machine_bundle(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ROOTS_VARIABLE, raising=False)


@pytest.fixture
def retry_clock(monkeypatch: pytest.MonkeyPatch) -> RetryClock:
    """The clock that model calls sent again wait on, so no test waits for real."""
    clock = RetryClock()
    monkeypatch.setattr("tenacity.time", clock)
    monkeypatch.setattr(retries, "wait_unless_interrupted", clock.wait)
    return clock
