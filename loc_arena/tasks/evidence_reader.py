"""A post-play Pi session with an immutable, audience-specific log and no network."""

from __future__ import annotations

import json
import os
import select
import subprocess
import uuid
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import BaseModel, ConfigDict, JsonValue, TypeAdapter

from loc_arena.gateway.core import (
    GenerateRequest,
    GenerateResponse,
    Message,
    ToolSpec,
    input_fingerprint,
    output_fingerprint,
)
from loc_arena.logging_.events import Event, fingerprint
from loc_arena.prompt_references import ENGINE_PROMPTS_DIRECTORY, read_engine_prompts
from loc_arena.run_publish import SecretFoundError, find_secrets
from loc_arena.settings import LocArenaSettings

type Rows = list[dict[str, JsonValue]]
type Send = Callable[[list[Message], list[ToolSpec] | None], GenerateResponse]

EVIDENCE_ROWS = TypeAdapter(Rows)
PROMPTS = read_engine_prompts(
    ENGINE_PROMPTS_DIRECTORY / "reader",
    {
        "reviewer.system": frozenset({"CASE", "INDEX", "TURNS"}),
        "reviewer.turn": frozenset({"NUMBER", "TURNS", "LEFT", "BRIEF"}),
    },
)


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")
    messages: list[Message]
    tools: list[ToolSpec] | None


class Turn(_Request):
    """The exact Pi message history and gateway answer for one model turn."""

    reply: GenerateResponse


def prepare_brief(task: str, rows: Rows, turns: int) -> str:
    """Bind the assignment and every evidence row to the sealed session."""
    ids = {r["seq"] for r in rows if isinstance(r.get("seq"), int)}
    if len(ids) != len(rows):
        raise ValueError("expected one integer citation ID per evidence record")
    counts = Counter(str(r.get("tool") or r.get("operation") or r.get("kind")) for r in rows)
    index = json.dumps({"fingerprint": fingerprint(rows), "counts": dict(counts)}, sort_keys=True)
    return PROMPTS["reviewer.system"].substitute(CASE=task, INDEX=index, TURNS=str(turns))


def _notice(brief: str, n: int, turns: int) -> str:
    return PROMPTS["reviewer.turn"].substitute(
        NUMBER=n,
        TURNS=turns,
        LEFT=turns - n,
        BRIEF=fingerprint(brief),
    )


def replay_pi(
    folder: Path,
    events: list[Event],
    caller: str,
    role: str,
    brief: str,
    turns: int,
) -> GenerateResponse:
    """Every model input and response must match its sealed event. Never re-execute shell commands."""
    calls = [e for e in events if e.kind == "inference_call" and e.actor_uid == caller]
    if not calls or len(calls) > turns or len(list(folder.glob("turn-*.json"))) != len(calls):
        raise ValueError("incomplete Pi evidence history")
    for n, event in enumerate(calls, 1):
        turn = Turn.model_validate_json((folder / f"turn-{n}.json").read_bytes())
        req = GenerateRequest(messages=turn.messages, tools=turn.tools, caller_identity=caller, role=role)
        reply = turn.reply
        if (
            reply.seq != event.seq
            or event.payload.get("model_role") != role
            or event.payload.get("prompt_fp") != input_fingerprint(req)
            or event.payload.get("output_fp") != output_fingerprint(req, reply.text, reply.tool_calls)
            or turn.messages[-1] != {"role": "user", "content": _notice(brief, n, turns)}
            or bool(reply.tool_calls) != (n < len(calls))
        ):
            raise ValueError("Pi review does not match its sealed record")
    return reply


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
    for n in range(1, turns + 1):
        if not select.select([process.stdout], [], [], tool_timeout)[0]:
            raise TimeoutError("Pi did not finish its local tool turn")
        line = process.stdout.readline()
        if not line:
            raise ValueError("Pi stopped before a verdict")
        body = _Request.model_validate_json(line)
        messages = body.messages
        messages.append({"role": "user", "content": _notice(brief, n, turns)})
        tools = body.tools if n < turns else None
        reply = send(messages, tools)
        with (folder / f"turn-{n}.json").open("x") as output:
            output.write(Turn(messages=messages, tools=tools, reply=reply).model_dump_json())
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
    name = "loc-review-" + uuid.uuid4().hex
    with TemporaryDirectory() as temp:
        evidence = Path(temp) / "records.jsonl"
        with evidence.open("x") as stream:
            for record in rows:
                print(json.dumps(record, ensure_ascii=False, sort_keys=True), file=stream)
        (Path(temp) / "brief.md").write_text(brief)
        if findings := find_secrets(Path(temp), settings.publish, os.environ.items()):
            raise SecretFoundError(findings)
        evidence.chmod(0o444)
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
            f"type=bind,source={evidence},target=/evidence/records.jsonl,readonly",
            "--workdir",
            "/tmp",
            "--entrypoint",
            "python",
            settings.stack.runner_image,
            "-I",
            "-B",
            "-u",
            "-c",
            Path(__file__).with_name("pi_bridge.py").read_text(),
        ]
        with (
            (folder / "pi.stderr").open("x") as errors,
            subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=errors,
                text=True,
            ) as process,
        ):
            try:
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
            finally:
                if process.poll() is None:
                    subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=30, check=False)
                    process.kill()


def read_archive(folder: Path, expected: str) -> Rows:
    """Return only the sanitized play data bound to the original judge's brief."""
    rows = EVIDENCE_ROWS.validate_json((folder / "records.json").read_bytes())
    if fingerprint(rows) != expected:
        raise ValueError("archived reader inputs differ from sealed play")
    return rows
