"""What a session keeps of the output of a pi that exits."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest
from loc_arena import pi_session
from loc_arena.pi_session import PiSession

ANSWER = {"role": "assistant", "content": [{"type": "text", "text": "done"}], "stopReason": "stop"}
# Once its input closes, it answers, settles and exits.
PI = f"""
import sys
sys.stdin.read()
print({json.dumps(json.dumps({"type": "message_end", "message": ANSWER}))})
print({json.dumps(json.dumps({"type": "agent_settled"}))})
"""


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
