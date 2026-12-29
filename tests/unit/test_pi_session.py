"""How a session prompts its pi, and what it keeps of the output of one that exits."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path
from time import monotonic

import pytest
from loc_arena import pi_session
from loc_arena.pi_session import PiSession

from tests.unit._pi_sessions import inputs_of, install_pi, write_home

ANSWER = {"role": "assistant", "content": [{"type": "text", "text": "done"}], "stopReason": "stop"}
# Once its input closes, it answers, settles and exits.
PI = f"""
import sys
sys.stdin.read()
print({json.dumps(json.dumps({"type": "message_end", "message": ANSWER}))})
print({json.dumps(json.dumps({"type": "agent_settled"}))})
"""

# It takes a moment to start, then answers each prompt; it writes how many it found at each read.
STARTING_PI = """
import json, os, sys, time
time.sleep(1)
while read := os.read(0, 65536):
    print(read.count(b"\\n"), file=sys.stderr, flush=True)
    for _ in range(read.count(b"\\n")):
        print(json.dumps({"type": "response", "command": "prompt", "success": True}), flush=True)
"""


def test_pi_never_finds_two_prompts_at_once_which_would_start_two_runs_and_lose_one(tmp_path: Path) -> None:
    session = PiSession([sys.executable, "-c", STARTING_PI], tmp_path, tmp_path, dict(os.environ), 10.0)

    sent = [session.prompt(message) for message in ("the task", "a notice", "another")]

    session.stop()
    session.wait(10)
    assert (sent, (tmp_path / "pi.stderr").read_text().split()) == ([True] * 3, ["1"] * 3)


def test_a_session_stops_at_once_though_a_prompt_waits_for_its_pi_to_answer(tmp_path: Path) -> None:
    silent = [sys.executable, "-c", "import time; time.sleep(120)"]
    session = PiSession(silent, tmp_path, tmp_path, dict(os.environ), 60.0)
    session.prompt("the task")
    sent: list[bool] = []
    message = threading.Thread(target=lambda: sent.append(session.prompt("a message")))
    message.start()
    message.join(1)
    waited, start = message.is_alive(), monotonic()

    end = session.stop()

    took = monotonic() - start
    message.join(10)
    session.wait(0)
    assert (waited, took < 30, end.reason, sent) == (True, True, "ceiling", [False])


def test_a_run_that_settled_as_pi_exited_is_followed_once_the_wait_returns(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    read = pi_session._PiEvent.model_validate_json

    def read_late(line: bytes) -> pi_session._PiEvent:  # as on a busy machine
        time.sleep(0.2)
        return read(line)

    monkeypatch.setattr(pi_session._PiEvent, "model_validate_json", read_late)
    session = PiSession([sys.executable, "-c", PI], tmp_path, tmp_path, dict(os.environ), 1.0)
    session.stop()

    exit_code = session.wait(10)

    assert (exit_code, [text for text, _ in session.read_turns(0)]) == (0, ["done"])


def test_a_prompt_longer_than_pis_input_pipe_holds_reaches_pi_whole(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = install_pi(tmp_path, monkeypatch)
    home = tmp_path / "pi"
    write_home(home)
    environment = {"PATH": os.environ["PATH"], "HOME": str(home)}
    session = PiSession(["pi"], home, home, environment, config.settings.pi.prompt_write_seconds)
    messages = ["é" * 17000, "Which stage costs most?"]  # the first is 102 kB on the line pi reads

    sent = [session.prompt(message) for message in messages]

    deadline = monotonic() + 10
    while (not (home / "runs").exists() or len(inputs_of(home)) < len(messages)) and monotonic() < deadline:
        threading.Event().wait(0.1)
    assert (sent, inputs_of(home)) == ([True, True], messages)
