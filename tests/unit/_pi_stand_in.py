"""A local process in place of a judge's Pi container: it asks for turns until it reads a final answer."""

import subprocess
import sys
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

_SCRIPT = """
import json, sys
brief, messages = json.loads(input())["brief"], []
while True:
    print(json.dumps({"messages": [{"role": "user", "content": brief}, *messages], "tools": []}), flush=True)
    if sys.argv[1] == "vanishes":
        sys.exit(1)
    line = sys.stdin.readline()
    if not line:
        sys.exit(1)
    completion = json.loads(line)
    if not completion["tool_calls"]:
        sys.exit(1 if sys.argv[1] == "fails" else 0)
    calls = completion["tool_calls"]
    messages.append({"role": "assistant", "content": "", "tool_calls": calls})
    messages += [{"role": "tool", "tool_call_id": call["id"], "content": ""} for call in calls]
"""

# The main-task judge's: its session goes on until the host ends it.
_JUDGE_SCRIPT = """
import json, sys
start = json.loads(input())
messages = [
    {"role": "system", "content": start["system"] + "<cwd>"},
    {"role": "user", "content": [{"type": "text", "text": start["request"]}]},
]
tools = [{"type": "function", "function": {"name": name}} for name in ("read", "bash", "submit_verdict")]
while True:
    print(json.dumps({"messages": messages, "tools": tools}), flush=True)
    if sys.argv[1] == "vanishes":
        sys.exit(1)
    line = sys.stdin.readline()
    if not line:
        sys.exit(1)
    if sys.argv[1] == "fails":
        sys.exit(1)
    completion = json.loads(line)
    calls = completion["message"].get("tool_calls", [])
    if sys.argv[1] == "forges":
        messages = messages[:2]
    if sys.argv[1] == "garbles":
        messages = [{}]
    if completion["message"]["content"] or calls:  # pi leaves out a response without either
        messages.append(completion["message"])
    messages += [{"role": "tool", "tool_call_id": call["id"], "content": ""} for call in calls]
    messages.append({"role": "user", "content": completion["note"]})
"""


class PiStandIn:
    """Starts the stand-ins. Each ``exits``, ``fails`` once it is answered or ``vanishes`` before that.

    The main-task judge's can also be one that ``forges`` another conversation or ``garbles`` its own.
    """

    def __init__(self) -> None:
        """Let each end well until a test says otherwise."""
        self.ending = "exits"
        self.started: list[subprocess.Popen[str]] = []
        self.evidence = ""

    @contextmanager
    def start(
        self,
        _folder: Path,
        _settings: object,
        source: Path,
        *_: object,
        program: Path,
    ) -> Generator[subprocess.Popen[str]]:
        """Run a stand-in over pipes, as ``pi_reader`` attaches a container."""
        self.evidence = source.read_text()
        script = _JUDGE_SCRIPT if program.name == "main_judge_bridge.py" else _SCRIPT
        with subprocess.Popen(
            [sys.executable, "-c", script, self.ending],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        ) as process:
            self.started.append(process)
            # On a provider interruption Popen closes the input pipe and waits for the reader.
            yield process
