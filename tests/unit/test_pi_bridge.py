"""The bridges that run a judge's pi: the settings they give it, and what passes between it and the host."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from loc_arena.tasks import judge_bridge, pi_bridge

# It sends one request, as pi does, and keeps what comes back.
CALLING_PI = """#!/usr/bin/env python3
import json, pathlib, sys, urllib.request
folder = pathlib.Path(__file__).parent
(folder / "arguments").write_text(json.dumps(sys.argv[1:]))
provider = json.loads((folder / ".pi/agent/models.json").read_text())["providers"]["review"]
body = {"model": "vendor/model", "messages": [{"role": "user", "content": sys.stdin.read()}], "tools": []}
request = urllib.request.Request(provider["baseUrl"] + "/chat/completions", json.dumps(body).encode())
(folder / "stream").write_bytes(urllib.request.urlopen(request).read())
"""


def install_pi(folder: Path, program: str) -> dict[str, str]:
    """Put ``program`` in the place of pi. The environment that finds it, with its home in ``folder``."""
    pi = folder / "pi"
    pi.write_text(program)
    pi.chmod(0o755)
    return {"PATH": f"{folder}{os.pathsep}{os.environ['PATH']}", "HOME": str(folder)}


def test_a_judges_pi_waits_for_an_answer_for_as_long_as_its_parent_makes_the_call(tmp_path: Path) -> None:
    subprocess.run(
        [sys.executable, pi_bridge.__file__],
        input=json.dumps({"model": "vendor/model", "window": 1000, "brief": "Judge."}) + "\n",
        env=install_pi(tmp_path, "#!/bin/sh\n"),
        text=True,
        check=True,
    )

    settings = json.loads((tmp_path / ".pi" / "agent" / "settings.json").read_text())
    assert settings["httpIdleTimeoutMs"] == 0


def test_the_main_judges_bridge_hands_pi_the_response_with_its_reasoning_and_the_hosts_note(
    tmp_path: Path,
) -> None:
    start = {
        "model": "vendor/model",
        "window": 1000,
        "system": "You judge.",
        "request": "One ticket.",
        "extension": "// the tool",
        "judge": {"description": "Submit."},
    }
    call = {"id": "1", "type": "function", "function": {"name": "read", "arguments": "{}"}}
    message = {"role": "assistant", "content": "", "tool_calls": [call], "reasoning": "Hm."}
    told = {"note": "Three turns left.", "mayRead": True}
    completion = {"message": message, "finish_reason": "tool_calls", "judge": told}

    session = subprocess.run(
        [sys.executable, judge_bridge.__file__],
        input=f"{json.dumps(start)}\n{json.dumps(completion)}\n",
        env=install_pi(tmp_path, CALLING_PI),
        capture_output=True,
        text=True,
        check=True,
    )

    assert json.loads(session.stdout) == {
        "messages": [{"role": "user", "content": "One ticket."}],
        "tools": [],
    }
    *events, end = (tmp_path / "stream").read_text().split("\n\n")[:-1]
    first, last = (json.loads(event.removeprefix("data: ")) for event in events)
    assert end == "data: [DONE]"
    assert first["judge"] == last["judge"] == told
    assert first["choices"][0]["delta"] == message | {"tool_calls": [{**call, "index": 0}]}
    assert last["choices"][0]["finish_reason"] == "tool_calls"
    arguments = json.loads((tmp_path / "arguments").read_text())
    values = dict(zip(arguments[1::2], arguments[2::2], strict=False))
    assert values["--tools"] == "read,bash,submit_verdict"
    assert Path(values["--system-prompt"]).read_text() == "You judge."
    assert Path(values["--extension"]).read_text() == "// the tool"
    assert json.loads((tmp_path / ".pi/agent/pi_judge.json").read_text()) == {"description": "Submit."}
    settings = json.loads((tmp_path / ".pi/agent/settings.json").read_text())
    assert settings == {
        "compaction": {"enabled": False},
        "retry": {"enabled": False},
        "httpIdleTimeoutMs": 0,
    }
