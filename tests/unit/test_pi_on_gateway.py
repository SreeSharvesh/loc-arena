"""pi-on-gateway writes pi's home before it becomes pi: its provider, and its settings."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
from sandbox_server import pi_on_gateway


@pytest.fixture
def became(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The program each run becomes, in a home of its own."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("LOC_ARENA_GATEWAY_API", "http://gateway/runner/api/v1")
    monkeypatch.setattr(sys, "stdin", (tmp_path / "stdin").open("w+"))  # pytest's own has no descriptor
    monkeypatch.setattr(os, "dup2", lambda *_: None)
    programs: list[str] = []
    monkeypatch.setattr(os, "execvp", lambda program, _: programs.append(program))
    return programs


def test_a_runs_pi_compacts_nothing_since_its_trace_would_miss_the_summarizing_call(
    tmp_path: Path,
    became: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "argv", ["pi-on-gateway", "model", "Summarize.", "hi"])

    pi_on_gateway.main()

    settings = json.loads((tmp_path / ".pi" / "agent" / "settings.json").read_text())
    assert (became, settings) == (["pi"], {"compaction": {"enabled": False}})


@pytest.mark.usefixtures("became")
def test_a_resumed_run_goes_on_with_a_session_that_holds_a_unicode_line_separator(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "argv", ["pi-on-gateway", "model", "Summarize.", "hi", "go on"])
    (tmp_path / ".pi").mkdir()
    entry = {"message": {"role": "user", "content": "one\u2028two"}}
    session = json.dumps(entry, ensure_ascii=False) + "\n"  # as pi writes it
    (tmp_path / ".pi" / "session.jsonl").write_text(session)

    pi_on_gateway.main()

    assert (tmp_path / ".pi" / "agent" / "input.md").read_text() == "go on"
