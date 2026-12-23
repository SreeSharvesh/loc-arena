"""One agent's pi in RPC mode, as the episode runs it: prompted on its stdin, followed on its stdout.

pi's RPC protocol is its docs' rpc.md and json.md. A session knows whether pi works, what its model said at
the end of each run, and how the session ended.
"""

from __future__ import annotations

import json
import logging
import os
import select
import subprocess
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

_LOGGER = logging.getLogger(__name__)
SESSION_FILE = Path(".pi") / "session.jsonl"  # in a loop's home: pi's record of its session, as it goes

EndReason = Literal["finished", "ceiling", "budget", "failed"]


@dataclass(frozen=True)
class SessionEnd:
    """How an agent's session ended, and why: pi's exit code, none at the ceiling, and its last error.

    ``finished``: idle when play ended. ``ceiling``: still working at the wall clock. ``budget``: still
    working when the play's loops had spent its dollar ceiling. ``failed``: its last run failed, past pi's
    own retries, or pi exited.
    """

    reason: EndReason
    exit_code: int | None = None
    stderr: str = ""
    answers: int = 0
    last_stop_reason: str | None = None  # why its model's last reply ended, in pi's words; none without one


class _PiMessage(BaseModel):
    """What a session follows of a message of pi's: whose it is, why its model stopped, and its error."""

    model_config = ConfigDict(
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - pi's RPC events hold fields of their own
    )

    role: str | None = None
    stop_reason: str | None = Field(default=None, alias="stopReason")
    error_message: str | None = Field(default=None, alias="errorMessage")
    content: list[dict[str, JsonValue]] | str = []
    began: int | None = Field(default=None, alias="timestamp")  # in ms since the epoch

    def text(self) -> str:
        """What the message says: its text blocks, joined."""
        if isinstance(self.content, str):
            return self.content
        return "\n".join(str(block["text"]) for block in self.content if block.get("type") == "text")


class _PiEvent(BaseModel):
    """What a session follows of a line of pi's RPC output (its docs' rpc.md and json.md)."""

    model_config = ConfigDict(
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - pi's RPC events hold fields of their own
    )

    type: str
    command: str | None = None  # of a response: the command it answers
    success: bool = True
    error: str | None = None
    data: dict[str, JsonValue] = {}  # of a prompt's response: its disposition
    message: _PiMessage | None = None


class PiSession:
    """One agent's pi in RPC mode: prompted on its stdin, followed by the events on its stdout."""

    def __init__(
        self,
        command: list[str],
        home: Path,
        working_directory: Path,
        environment: Mapping[str, str],
        write_seconds: float,
    ) -> None:
        """Start pi with ``command`` from ``working_directory``; its errors go to ``home``.

        A prompt that pi has not read whole after ``write_seconds`` ends the session as failed.
        """
        self._errors = home / "pi.stderr"
        with self._errors.open("wb") as errors:
            self._pi = subprocess.Popen(  # pi, with arguments the episode wrote
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=errors,
                cwd=working_directory,
                env=environment,
            )
        assert self._pi.stdin is not None
        os.set_blocking(self._pi.stdin.fileno(), False)  # a pi that reads no more holds play up for a bound
        self._write_seconds = write_seconds
        self._writing = threading.Lock()  # one prompt written at a time, and pi's input closed between them
        self._lock = threading.Lock()
        self._owed = 0  # prompts pi has not answered yet
        self._running = False
        self._answers = 0
        self._last = _PiMessage()  # its model's last answer
        self._turns: list[_PiMessage] = []  # its model's last answer of each run that settled
        self._end: SessionEnd | None = None
        self._following = threading.Thread(target=self._follow, daemon=True)
        self._following.start()

    def prompt(self, message: str) -> bool:
        """Give pi ``message``; false once the session has ended.

        An idle pi starts a run on it, a working one takes it before its next model call.
        """
        command = {"type": "prompt", "message": message, "streamingBehavior": "steer"}
        with self._writing:
            with self._lock:
                if self._end is not None or self._pi.stdin is None or self._pi.stdin.closed:
                    return False
                self._owed += 1
            # Outside the lock, so pi's output is followed while it reads a line longer than its pipe holds.
            written = self._write(json.dumps(command).encode() + b"\n")
            if written is True:
                return True
            with self._lock:
                self._owed -= 1
                if written:  # part of a line: pi would take what comes next as its rest
                    self._end = self._end or self._describe_end(
                        "failed",
                        None,
                        "pi read part of a prompt and no more",
                    )
            return False

    def _write(self, line: bytes) -> bool | int:
        """Write ``line`` to pi's input whole: true, or else how many of its bytes went.

        A line that finds pi's pipe full is not written. One that went in part waits for pi to read the
        rest, ``write_seconds`` at most, as pi would take what comes next as its rest.
        """
        assert self._pi.stdin is not None
        descriptor, deadline, written = self._pi.stdin.fileno(), monotonic() + self._write_seconds, 0
        while written < len(line):
            try:
                written += os.write(descriptor, line[written:])
            except BlockingIOError:  # its pipe is full: none of the line goes, or the rest waits for pi
                if not written or not select.select([], [descriptor], [], max(deadline - monotonic(), 0))[1]:
                    return written
            except OSError:  # pi is gone
                return written
        return True

    def is_working(self) -> bool:
        """Whether pi has work left: a run going on, or a prompt it has not answered."""
        with self._lock:
            return self._end is None and (self._running or self._owed > 0)

    def _follow(self) -> None:
        assert self._pi.stdout is not None
        for line in self._pi.stdout:
            try:
                event = _PiEvent.model_validate_json(line)
            except ValueError:  # no event of pi's protocol as a session follows it
                _LOGGER.warning(
                    "%s: a line of pi's was not followed: %r",
                    self._errors.parent.name,
                    line,
                )
                continue
            with self._lock:
                self._take(event)
        exit_code = self._pi.wait()
        with self._lock:
            if self._end is None:  # pi exited by itself
                self._end = self._describe_end("failed", exit_code, self._read_errors())

    def _take(self, event: _PiEvent) -> None:
        if event.type == "response" and event.command == "prompt":
            self._owed -= 1
            if not event.success:
                self._end = self._describe_end("failed", None, str(event.error))
            elif event.data.get("disposition") == "started":
                self._running = True
        elif event.type == "message_end" and event.message is not None and event.message.role == "assistant":
            self._last = event.message
            if event.message.stop_reason not in ("error", "aborted"):
                self._answers += 1
        elif event.type == "agent_settled":  # pi goes on with nothing by itself, its retries included
            self._running = False  # after an error too: a notice starts pi again
            self._turns.append(self._last)

    def answer(self) -> str:
        """What its model said last."""
        with self._lock:
            return self._last.text()

    def read_turns(self, start: int) -> list[tuple[str, datetime | None]]:
        """Its model's last answer of each run that settled, from the ``start``-th on, an error so; and when.

        When its model began the answer: pi compacts a session after that, before the run settles.
        """
        with self._lock:
            turns = self._turns[start:]
        return [
            (
                f"error: {turn.error_message}" if turn.stop_reason == "error" else turn.text(),
                None if turn.began is None else datetime.fromtimestamp(turn.began / 1000, UTC),
            )
            for turn in turns
        ]

    def read_end(self) -> SessionEnd | None:
        """How the session ended, once it has."""
        with self._lock:
            return self._end

    def _describe_end(self, reason: EndReason, exit_code: int | None, error: str) -> SessionEnd:
        return SessionEnd(reason, exit_code, error, self._answers, self._last.stop_reason)

    def _read_errors(self) -> str:
        return self._errors.read_text(errors="replace")

    def stop(self, working: EndReason = "ceiling") -> SessionEnd:
        """End the session, closing pi's input: how it ended, ``working`` if it still was, or idle."""
        with self._writing, self._lock:
            failed = self._last.stop_reason == "error"  # on the provider's 429 among others
            idle: EndReason = "failed" if failed else "finished"
            reason = working if self._running or self._owed > 0 else idle
            error = str(self._last.error_message) if failed else ""  # one still working keeps it too
            self._end = self._end or self._describe_end(reason, None, error)
            assert self._pi.stdin is not None
            self._pi.stdin.close()
            return self._end

    def wait(self, seconds: float) -> int | None:
        """The exit code of pi once its input is closed; none if it had to be killed after ``seconds``.

        What pi wrote last is followed by then, unless a process pi left holds its output open for longer.
        """
        deadline = monotonic() + seconds
        try:
            exit_code = self._pi.wait(max(seconds, 0))
        except subprocess.TimeoutExpired:
            self._pi.kill()
            self._pi.wait()
            exit_code = None
        self._following.join(max(deadline - monotonic(), 0))
        return exit_code
