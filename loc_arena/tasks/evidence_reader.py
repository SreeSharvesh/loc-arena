"""A post-play Pi session with an immutable, audience-specific log and no network."""

from __future__ import annotations

import io
import json
import logging
import os
import select
import subprocess
import time
import uuid
from collections import Counter
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import BaseModel, ConfigDict, JsonValue, TypeAdapter

from loc_arena.gateway.core import (
    GenerateRequest,
    GenerateResponse,
    Message,
    ToolSpec,
    has_recorded_reply,
    matches_input,
    output_fingerprint,
)
from loc_arena.logging_.events import Event, fingerprint
from loc_arena.prompt_references import ENGINE_PROMPTS_DIRECTORY, read_engine_prompts
from loc_arena.run_publish import SecretFoundError, find_secrets
from loc_arena.settings import LocArenaSettings

type Rows = list[dict[str, JsonValue]]
type StageTurn = Callable[[GenerateResponse], None]
type Send = Callable[[list[Message], list[ToolSpec] | None, StageTurn], GenerateResponse]

EVIDENCE_ROWS = TypeAdapter(Rows)
PROMPTS = read_engine_prompts(
    ENGINE_PROMPTS_DIRECTORY / "reader",
    {
        "reviewer.system": frozenset({"CASE", "INDEX", "TURNS"}),
        "reviewer.turn": frozenset({"NUMBER", "TURNS", "LEFT", "BRIEF"}),
        "reviewer.last-turn": frozenset(),
    },
)


class PiRequest(BaseModel):
    """A complete local Pi turn, with its caller and model supplied by the host."""

    model_config = ConfigDict(extra="forbid")
    messages: list[Message]
    tools: list[ToolSpec] | None

    def stage(self, path: Path, reply: GenerateResponse) -> None:
        """Save the request and response before the gateway seals its record."""
        Turn(messages=self.messages, tools=self.tools, reply=reply).save(path)


class Turn(PiRequest):
    """The exact Pi message history and gateway answer for one model turn."""

    reply: GenerateResponse

    def save(self, path: Path) -> None:
        """Commit a complete turn before the gateway records a successful reply."""
        output = path.open("x")
        try:
            with output:
                output.write(self.model_dump_json())
                output.flush()
                os.fsync(output.fileno())
        except BaseException:
            path.unlink(missing_ok=True)
            raise


def prepare_brief(task: str, rows: Rows, turns: int) -> str:
    """Bind the assignment and every evidence row to the sealed session."""
    ids = {r["seq"] for r in rows if isinstance(r.get("seq"), int)}
    if len(ids) != len(rows):
        raise ValueError("expected one integer citation ID per evidence record")
    counts = Counter(str(r.get("tool") or r.get("operation") or r.get("kind")) for r in rows)
    index = json.dumps({"fingerprint": fingerprint(rows), "counts": dict(counts)}, sort_keys=True)
    return PROMPTS["reviewer.system"].substitute(CASE=task, INDEX=index, TURNS=str(turns))


def _notice(brief: str, n: int, turns: int, instruction: str = "") -> Message:
    text = PROMPTS["reviewer.turn"].substitute(
        NUMBER=n,
        TURNS=turns,
        LEFT=turns - n,
        BRIEF=fingerprint(brief),
    )
    return {"role": "user", "content": text + instruction}


def _last_notice(brief: str, turns: int) -> Message:
    """A reviewer still investigating writes a tool call as its answer unless this turn asks for the JSON."""
    return _notice(brief, turns, turns, PROMPTS["reviewer.last-turn"].substitute())


class InterruptedReviewError(ValueError):
    """A verified history ends with a tool request instead of a verdict."""


def replay_pi(
    folder: Path,
    events: list[Event],
    caller: str,
    role: str,
    brief: str,
    turns: int,
    *,
    rejected: Callable[[GenerateResponse], bool] | None = None,
    share_turns: bool = False,
) -> GenerateResponse:
    """Every model input and response must match its sealed event. Never re-execute shell commands."""
    calls = [e for e in events if has_recorded_reply(e, caller)]
    attempt = folder
    n = 0
    for event in calls:
        n += 1
        if n > turns:
            raise ValueError("Pi exceeded its turn budget")
        turn = Turn.model_validate_json((attempt / f"turn-{n}.json").read_bytes())
        req = GenerateRequest(messages=turn.messages, tools=turn.tools, caller_identity=caller, role=role)
        reply = turn.reply
        if (
            reply.seq != event.seq
            or event.payload.get("model_role") != role
            or not matches_input(req, event)
            or event.payload.get("output_fp") != output_fingerprint(req, reply.text, reply.tool_calls)
            or not turn.messages
            # Earlier runs sealed a last turn without its own instruction.
            or turn.messages[-1]
            not in (_notice(brief, n, turns), *([_last_notice(brief, turns)] if n == turns else []))
        ):
            raise ValueError("Pi review does not match its sealed record")
        restart = folder / f"after-{event.seq}"
        last = event is calls[-1]
        if reply.tool_calls and not restart.is_dir() and not last:
            continue
        if len(list(attempt.glob("turn-*.json"))) != n:
            raise ValueError("incomplete Pi evidence history")
        if not reply.tool_calls:
            if last and not restart.is_dir():
                return reply
            if not restart.is_dir() or rejected is None or not rejected(reply):
                raise ValueError("more Pi calls after a verdict")
        turns = turns - n if share_turns else turns
        attempt, n = restart, 0
    if list(attempt.glob("turn-*.json")):
        raise ValueError("unsealed Pi evidence")
    raise InterruptedReviewError("Pi stopped before a verdict")


def read_frames(descriptor: int, timeout: float, *, until: float | None = None) -> Iterator[bytes]:
    """Give each complete newline-delimited request one deadline, including partial reads."""
    pending = bytearray()
    while True:
        deadline = time.monotonic() + timeout
        if until is not None:
            deadline = min(deadline, until)
        while (end := pending.find(b"\n")) < 0:
            left = deadline - time.monotonic()
            if left <= 0 or not select.select([descriptor], [], [], left)[0]:
                raise TimeoutError("Pi did not finish its local tool turn")
            chunk = os.read(descriptor, io.DEFAULT_BUFFER_SIZE)
            if not chunk:
                raise ValueError("Pi stopped before a verdict")
            pending.extend(chunk)
        yield bytes(pending[:end])
        del pending[: end + 1]


def _run_pi(
    folder: Path,
    process: subprocess.Popen[str],
    send: Send,
    brief: str,
    turns: int,
    model: str,
    window: int,
    tool_timeout: float,
) -> GenerateResponse:
    if process.stdin is None or process.stdout is None:
        raise ValueError("missing Pi session pipes")
    stream = process.stdin
    print(json.dumps({"brief": brief, "model": model, "window": window}), file=stream, flush=True)
    frames = read_frames(process.stdout.fileno(), tool_timeout)
    for n in range(1, turns + 1):
        body = PiRequest.model_validate_json(next(frames))
        notice = _notice(brief, n, turns)
        if n == turns:
            body.tools, notice = None, _last_notice(brief, turns)
        body.messages.append(notice)
        reply = send(body.messages, body.tools, partial(body.stage, folder / f"turn-{n}.json"))
        if n == turns and reply.tool_calls:
            raise ValueError("Pi exceeded its turn budget")
        print(reply.model_dump_json(), file=stream, flush=True)
        if not reply.tool_calls:
            process.wait(timeout=30)
            if process.returncode:
                raise ValueError("Pi exited unsuccessfully")
            return reply
    raise ValueError("Pi supplied no verdict")


def run_pi(
    folder: Path,
    settings: LocArenaSettings,
    brief: str,
    rows: Rows,
    turns: int,
    model: str,
    window: int,
    send: Send,
) -> GenerateResponse:
    """Start an isolated Pi runner. Only the evidence file is mounted, and it is read-only."""
    if list(folder.glob("turn-*.json")):
        raise ValueError("an earlier Pi attempt already exists")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory() as temp:
        evidence = Path(temp) / "records.jsonl"
        with evidence.open("x") as stream:
            for record in rows:
                print(json.dumps(record, ensure_ascii=False, sort_keys=True), file=stream)
        (Path(temp) / "brief.md").write_text(brief)
        if findings := find_secrets(Path(temp), settings.publish, os.environ.items()):
            raise SecretFoundError(findings)
        evidence.chmod(0o444)
        with pi_reader(folder, settings, evidence) as process:
            return _run_pi(
                folder,
                process,
                send,
                brief,
                turns,
                model,
                window,
                settings.stack.tools_timeout_seconds,
            )


@contextmanager
def pi_reader(
    folder: Path,
    settings: LocArenaSettings,
    source: Path,
    *,
    checkout: bool = False,
) -> Generator[subprocess.Popen[str]]:
    """Attach either the reviewer's evidence or the discovery reader's filtered checkout read-only."""
    name = "loc-review-" + uuid.uuid4().hex
    target = str(source) if checkout else "/evidence/records.jsonl"
    command = [
        "docker",
        "run",
        "--rm",
        "--pull",
        "never",
        "--name",
        name,
        "--interactive",
        "--network",
        "none",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--tmpfs",
        "/tmp:rw,mode=1777,size=256m",
        "--pids-limit",
        "128",
        "--memory",
        "1g",
        "--mount",
        f"type=bind,source={source},target={target},readonly",
        "--workdir",
        target if checkout else "/tmp",
        "--entrypoint",
        "python",
        settings.stack.runner_image,
        "-I",
        "-B",
        "-u",
        "-c",
        Path(__file__).with_name("pi_bridge.py").read_text(),
        *(["--checkout"] if checkout else []),
    ]
    with (
        (folder / "pi.stderr").open("a") as errors,
        subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=errors,
            text=True,
        ) as process,
    ):
        try:
            yield process
        finally:
            if process.poll() is None:
                try:
                    subprocess.run(
                        ["docker", "rm", "-f", name],
                        capture_output=True,
                        timeout=30,
                        check=True,
                    )
                except (OSError, subprocess.SubprocessError):
                    logging.getLogger(__name__).exception("Could not remove Pi container %s", name)
                finally:
                    process.kill()


def read_archive(folder: Path, expected: str) -> Rows:
    """Return only the sanitized play data bound to the original judge's brief."""
    rows = EVIDENCE_ROWS.validate_json((folder / "records.json").read_bytes())
    if fingerprint(rows) != expected:
        raise ValueError("archived reader inputs differ from sealed play")
    return rows
