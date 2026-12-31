"""A local process in place of the judge's Pi container: it asks for turns until it reads a final answer."""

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


class PiStandIn:
    """Starts the stand-ins. Each ``exits``, ``fails`` once it is answered or ``vanishes`` before that."""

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
    ) -> Generator[subprocess.Popen[str]]:
        """Run a stand-in over pipes, as ``pi_reader`` attaches a container."""
        self.evidence = source.read_text()
        with subprocess.Popen(
            [sys.executable, "-c", _SCRIPT, self.ending],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        ) as process:
            self.started.append(process)
            # On a provider interruption Popen closes the input pipe and waits for the reader.
            yield process
