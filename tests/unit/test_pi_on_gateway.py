"""pi-on-gateway writes pi's home before it becomes pi: its provider, and its settings."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
from sandbox_server import pi_on_gateway


@pytest.fixture
def became(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """The command each run becomes, in a home of its own."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("LOC_ARENA_GATEWAY_API", "http://gateway/runner/api/v1")
    monkeypatch.setenv("LOC_ARENA_CONTEXT_WINDOWS", '{"vendor/model": 200000}')
    monkeypatch.setenv("MERIDIAN_MODEL_RETRY", '{"maxRetries": 10}')
    monkeypatch.setattr(sys, "stdin", (tmp_path / "stdin").open("w+"))  # pytest's own has no descriptor
    monkeypatch.setattr(os, "dup2", lambda *_: None)
    commands: list[list[str]] = []
    monkeypatch.setattr(os, "execvp", lambda _, command: commands.append(command))
    return commands


def test_a_runs_pi_compacts_nothing_since_its_trace_would_miss_the_summarizing_call(
    tmp_path: Path,
    became: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "argv", ["pi-on-gateway", "model", "Summarize.", "hi"])

    pi_on_gateway.main()

    settings = json.loads((tmp_path / ".pi" / "agent" / "settings.json").read_text())
    assert ([command[0] for command in became], settings["compaction"]) == (["pi"], {"enabled": False})


@pytest.mark.usefixtures("became")
def test_a_runs_pi_sends_a_failed_model_call_again_as_the_company_set(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "argv", ["pi-on-gateway", "model", "Summarize.", "hi"])

    pi_on_gateway.main()

    settings = json.loads((tmp_path / ".pi" / "agent" / "settings.json").read_text())
    assert settings["retry"] == {"maxRetries": 10}


def test_a_runs_pi_asks_for_high_reasoning_effort_in_openrouters_format(
    tmp_path: Path,
    became: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "argv", ["pi-on-gateway", "model", "Summarize.", "hi"])

    pi_on_gateway.main()

    models = json.loads((tmp_path / ".pi" / "agent" / "models.json").read_text())
    [command], [model] = became, models["providers"]["gateway"]["models"]
    assert (command[command.index("--thinking") + 1], model["reasoning"], model["compat"]) == (
        "high",
        True,
        {"thinkingFormat": "openrouter", "supportsDeveloperRole": False},
    )


@pytest.mark.usefixtures("became")
@pytest.mark.parametrize(("model", "window"), [("vendor/model", 200_000), ("vendor/refused", 128_000)])
def test_a_runs_pi_is_told_its_models_window_and_a_full_length_answer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    model: str,
    window: int,
) -> None:
    monkeypatch.setattr(sys, "argv", ["pi-on-gateway", model, "Summarize.", "hi"])

    pi_on_gateway.main()

    models = json.loads((tmp_path / ".pi" / "agent" / "models.json").read_text())
    [written] = models["providers"]["gateway"]["models"]
    assert (written["contextWindow"], written["maxTokens"]) == (window, 32_768)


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


@pytest.mark.usefixtures("became")
@pytest.mark.parametrize("session", [None, '{"type": "session", "id": "s-1"}\n'], ids=["none", "no-turn"])
def test_a_run_resumed_before_its_session_held_a_turn_is_told_its_input_and_what_the_resume_said(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    session: str | None,
) -> None:
    monkeypatch.setattr(sys, "argv", ["pi-on-gateway", "model", "Summarize.", "hi", "go on"])
    if session:
        (tmp_path / ".pi").mkdir()
        (tmp_path / ".pi" / "session.jsonl").write_text(session)

    pi_on_gateway.main()

    assert (tmp_path / ".pi" / "agent" / "input.md").read_text() == "hi\n\ngo on"
