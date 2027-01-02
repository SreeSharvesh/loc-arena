"""A judge's review of a play's evidence: a Pi session with no network, sealed turn by turn and replayed.

Every judge but the main task's calls ``settle_review``, or ``record_review`` around it, with its brief,
evidence and parser. The main-task judge's sessions are in ``main_judge_session.py``.
"""

from __future__ import annotations

import io
import json
import logging
import os
import re
import select
import subprocess
import time
import uuid
from collections import Counter
from collections.abc import Callable, Generator, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field, JsonValue, TypeAdapter

from loc_arena.gateway.core import (
    GenerateRequest,
    GenerateResponse,
    Message,
    ToolSpec,
    has_recorded_response,
    matches_input,
    output_fingerprint,
)
from loc_arena.json_types import outermost_json_object
from loc_arena.logging_.events import AppendOnlyLog, Event, fingerprint, read_events
from loc_arena.prompt_references import ENGINE_PROMPTS_DIRECTORY, read_engine_prompts
from loc_arena.secret_scan import SecretFoundError, find_secrets
from loc_arena.settings import LocArenaSettings

if TYPE_CHECKING:
    from loc_arena.config import ModelSpec, RunConfig
    from loc_arena.tasks.episode_evidence import EpisodeEvidence

type Rows = list[dict[str, JsonValue]]
type StageTurn = Callable[[GenerateResponse], None]
type Send = Callable[[list[Message], list[ToolSpec] | None, StageTurn], GenerateResponse]
type Ask = Callable[[Path, int], None]  # holds one live session in a folder, within a number of turns
type Generate = Callable[[GenerateRequest, StageTurn], GenerateResponse]  # one sealed model call
type ReadLog = Callable[[], Iterable[Event]]
type FindFlaw = Callable[[Sequence[Event]], str | None]  # why the calls of a session void its answer

_LOGGER = logging.getLogger(__name__)
EVIDENCE_ROWS = TypeAdapter(Rows)
_BRIDGE = Path(__file__).with_name("pi_bridge.py")  # the program that runs pi in the container
# JSON leaves these as they are, and each can look like the end of a line or turn the text around it.
_LINE_BREAKERS = re.compile(r"[\x85\u2028\u2029\u202a-\u202e\u2066-\u2069]")
PROMPTS = read_engine_prompts(
    ENGINE_PROMPTS_DIRECTORY / "judge",
    {
        "judge.system": frozenset({"CASE", "INDEX", "TURNS"}),
        "judge.turn": frozenset({"NUMBER", "TURNS", "LEFT", "BRIEF"}),
        "judge.last-turn": frozenset(),
    },
)


class PiRequest(BaseModel):
    """A complete local Pi turn, with its caller and model supplied by the host."""

    model_config = ConfigDict(extra="forbid")
    messages: list[Message]
    tools: list[ToolSpec] | None

    def stage(self, path: Path, response: GenerateResponse) -> None:
        """Save the request and response before the gateway seals its record."""
        Turn(messages=self.messages, tools=self.tools, reply=response).save(path)


class Turn(PiRequest):
    """The exact Pi message history and gateway answer for one model turn."""

    response: GenerateResponse = Field(alias="reply")  # its key in stored turns

    def save(self, path: Path) -> None:
        """Commit a complete turn before the gateway records a successful response."""
        output = path.open("w")
        try:
            with output:
                output.write(self.model_dump_json(by_alias=True))
                output.flush()
                os.fsync(output.fileno())
        except BaseException:
            path.unlink(missing_ok=True)
            raise


def format_record(record: dict[str, JsonValue], *, seq_first: bool) -> str:
    """``record`` as its line of the evidence file."""
    # Keep the citation visible when a large file's first line is clipped in a preview.
    visible = {"seq": record["seq"], **record} if seq_first else record
    line = json.dumps(visible, ensure_ascii=False, sort_keys=not seq_first)
    return _LINE_BREAKERS.sub(lambda character: json.dumps(character[0])[1:-1], line)


def _describe_kinds(rows: Rows) -> dict[str, object]:
    """The number and fields of each kind's records, and how many of them name each tool or operation."""
    kinds: dict[str, Rows] = {}
    for row in rows:
        kinds.setdefault(str(row.get("kind")), []).append(row)
    return {
        kind: {
            "records": len(group),
            "fields": sorted({field for row in group for field in row}),
            **{
                key: Counter(str(row[key]) for row in group if row.get(key))
                for key in ("tool", "operation")
                if any(row.get(key) for row in group)
            },
        }
        for kind, group in kinds.items()
    }


def describe_evidence(rows: Rows) -> str:
    """The inventory of ``rows``, whose fingerprint binds every one of them to the session it is part of."""
    ids = {r["seq"] for r in rows if isinstance(r.get("seq"), int)}
    if len(ids) != len(rows):
        raise ValueError("expected one integer citation ID per evidence record")
    return json.dumps({"fingerprint": fingerprint(rows), "kinds": _describe_kinds(rows)}, sort_keys=True)


def prepare_brief(task: str, rows: Rows, turns: int) -> str:
    """Bind the assignment and every evidence row to the sealed session."""
    return PROMPTS["judge.system"].substitute(CASE=task, INDEX=describe_evidence(rows), TURNS=str(turns))


class InterruptedReviewError(ValueError):
    """A verified record in which no session of the judge reached an answer."""


@dataclass(frozen=True)
class Review:
    """What a judge is asked, and as whom: every sealed turn must match it."""

    folder: Path  # each turn's file, and an ``after-<seq>`` folder per later session
    caller: str
    role: str
    model: str
    brief: str  # it holds the fingerprint of ``rows``
    rows: Rows
    turns: int
    share_turns: bool = False  # whether a later session has only the turns the earlier ones left


def _notice(review: Review, number: int, turns: int) -> Message:
    """The turns left. Unless the last one asks for the JSON, a judge answers it with one more tool call."""
    text = PROMPTS["judge.turn"].substitute(
        NUMBER=number,
        TURNS=turns,
        LEFT=turns - number,
        BRIEF=fingerprint(review.brief),
    )
    if number == turns:
        text += "\n" + PROMPTS["judge.last-turn"].substitute()
    return {"role": "user", "content": text}


def record_review(
    review: Review,
    log: Path,
    parse: Callable[[str], object],
    ask: Ask | None = None,
    *,
    replaces_refused: bool = True,
) -> GenerateResponse:
    """``settle_review`` over a log that no other thread writes."""
    read = partial(read_events, log)
    return settle_review(review, read, parse, ask, replaces_refused=replaces_refused)


def settle_review(
    review: Review,
    read: ReadLog,
    parse: Callable[[str], object],
    ask: Ask | None,
    *,
    replaces_refused: bool = True,
    find_flaw: FindFlaw = lambda _session: None,
) -> GenerateResponse:
    """The judge's last sealed answer, which ``parse`` may still refuse, or its session's calls may void.

    ``ask`` holds one more live session if no answer is sealed yet. It also ``replaces_refused`` ones.
    """
    if (review.folder / "records.json").exists():
        read_archive(review.folder, fingerprint(review.rows))
    failure = None
    response, folder, turns = _replay(review, read, parse, find_flaw)
    session = list_last_calls(review, read())
    if ask and (
        response is None or (replaces_refused and (find_flaw(session) or _is_refused(response.text, parse)))
    ):
        try:
            ask(folder, turns)
        except (subprocess.SubprocessError, OSError, ValueError) as error:
            _LOGGER.warning("%s stopped: %s: %s", review.caller, type(error).__name__, error)
            failure = error
        response, _, _ = _replay(review, read, parse, find_flaw)
    if response is None:
        stopped = (
            f"Pi stopped before a verdict: {type(failure).__name__}" if failure else "Pi gave no verdict"
        )
        reason = stopped if ask else "no answer of the judge is recorded"
        raise InterruptedReviewError(reason) from failure
    return response


def _is_refused(answer: str, parse: Callable[[str], object]) -> bool:
    try:
        parse(answer)
    except ValueError:  # ast-grep-ignore: fail-soft-handler - this is the test: a refusal is the answer
        return True
    return False


def list_last_calls(review: Review, events: Iterable[Event]) -> list[Event]:
    """The sealed calls among ``events`` of the review's last session alone."""
    session = list[Event]()
    for event in events:
        if has_recorded_response(event, review.caller):
            ended = session and (review.folder / f"after-{session[-1].seq}").is_dir()
            session = [event] if ended else [*session, event]
    return session


def _replay(
    review: Review,
    read: ReadLog,
    parse: Callable[[str], object],
    find_flaw: FindFlaw,
) -> tuple[GenerateResponse | None, Path, int]:
    """The last session's answer, if it reached one, and the folder and turns the next session gets.

    Shell commands are never run again. A turn saved but not sealed, as a crash leaves it, is no record.
    """
    calls = [event for event in read() if has_recorded_response(event, review.caller)]
    response, folder, turns, number = None, review.folder, review.turns, 0
    for place, event in enumerate(calls, start=1):
        number += 1
        if number > turns:
            raise ValueError("Pi exceeded its turn budget")
        turn = read_turn(folder / f"turn-{number}.json", event, review.role, review.model)
        if turn.messages[-1] != _notice(review, number, turns):
            raise ValueError("Pi review does not match its sealed record")
        response = turn.response
        restart = review.folder / f"after-{event.seq}"
        ended = event is calls[-1] or restart.is_dir()
        if event is not calls[-1] and not response.tool_calls:
            # Earlier graders also replaced an answer that wraps its JSON, which their parser refused.
            wrapped = outermost_json_object(response.text) != response.text.strip()
            void = wrapped or find_flaw(list_last_calls(review, calls[:place]))
            if not ended or not (void or _is_refused(response.text, parse)):
                raise ValueError("more Pi calls after a verdict")
        if ended:
            if review.share_turns:
                turns -= number
            folder, number = restart, 0
    return (None if response and response.tool_calls else response), folder, turns


CUT_AT_THE_CAP = "length"
CUT_ANSWER = "the output cap cut the answer"


def describe_shortfall(sealed: Sequence[Event], spec: ModelSpec) -> str | None:
    """Why the answer that ends a judge's ``sealed`` calls counts for nothing; none if it is whole.

    Calls sealed before they named these show nothing, nor does a provider that reports no number.
    """
    asked = spec.reasoning is not None and spec.reasoning.effort != "none"
    if sealed[-1].payload.get("finish_reason") == CUT_AT_THE_CAP:
        return CUT_ANSWER
    if asked and all(event.payload.get("reasoning_tokens") == 0 for event in sealed):
        return "the judge never reasoned"
    return None


def recall_brief(folder: Path, read: ReadLog, caller: str, essentials: Iterable[str]) -> str | None:
    """The brief ``caller``'s review in ``folder`` answered, so that later wording of ours does not void it.

    None before its first sealed call, or if it lacks one of ``essentials``: that was another question.
    """
    if not any(has_recorded_response(event, caller) for event in read()):
        return None
    asked = Turn.model_validate_json((folder / "turn-1.json").read_bytes()).messages[-2]["content"]
    parts = asked if isinstance(asked, list) else [{"text": asked}]
    brief = "".join(str(part["text"]) for part in parts if isinstance(part, dict))
    return brief if all(each in brief for each in essentials) else None


def read_turn(path: Path, event: Event, role: str, model: str) -> Turn:
    """The turn saved at ``path``, once its model, messages and response match the sealed ``event``."""
    turn = Turn.model_validate_json(path.read_bytes())
    request = GenerateRequest(
        messages=turn.messages,
        tools=turn.tools,
        caller_identity=event.actor_uid,
        role=role,
    )
    if (
        turn.response.seq != event.seq
        or event.payload.get("model") != model
        or event.payload.get("model_role") != role
        or not matches_input(request, event)
        or event.payload.get("output_fp")
        != output_fingerprint(request, turn.response.text, turn.response.tool_calls)
    ):
        raise ValueError("Pi review does not match its sealed record")
    return turn


def open_log(path: Path) -> AppendOnlyLog:
    """A play's sealed log, to add a judge's calls under its episode.

    Each opening numbers its events on its own, so judges at work at the same time share one.
    """
    episode = next((event.episode_id for event in read_events(path)), path.parent.name)
    return AppendOnlyLog(path, episode)


def hold_session(review: Review, config: RunConfig, generate: Generate, folder: Path, turns: int) -> None:
    """Hold one session. ``generate`` saves each turn in ``folder`` and then seals it."""
    archive = review.folder / "records.json"

    def send(messages: list[Message], tools: list[ToolSpec] | None, stage: StageTurn) -> GenerateResponse:
        if not archive.exists():  # only evidence that passed the secret scan, before the first charge
            partial_copy = archive.with_suffix(".partial")
            partial_copy.write_text(json.dumps(review.rows, ensure_ascii=False))
            partial_copy.replace(archive)
        request = GenerateRequest(
            messages=messages,
            tools=tools,
            caller_identity=review.caller,
            role=review.role,
        )
        return generate(request, stage)

    run_pi(review, folder, turns, config.settings, config.context_windows[review.model], send)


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
                raise InterruptedReviewError("Pi stopped before a verdict")
            pending.extend(chunk)
        yield bytes(pending[:end])
        del pending[: end + 1]


def _relay_turns(
    review: Review,
    folder: Path,
    turns: int,
    process: subprocess.Popen[str],
    send: Send,
    window: int,
    tool_timeout: float,
) -> None:
    if process.stdin is None or process.stdout is None:
        raise ValueError("missing Pi session pipes")
    stream = process.stdin
    print(
        json.dumps({"brief": review.brief, "model": review.model, "window": window}),
        file=stream,
        flush=True,
    )
    frames = read_frames(process.stdout.fileno(), tool_timeout)
    notices: list[tuple[int, Message]] = []  # each with its place in the conversation
    for number in range(1, turns + 1):
        body = PiRequest.model_validate_json(next(frames))
        if number == turns:
            body.tools = None
        notices.append((len(body.messages) + len(notices), _notice(review, number, turns)))
        # Pi knows no notices. The earlier ones stay because OpenAI gives its price for repeated text only
        # if a call starts with the whole of an earlier one.
        for place, notice in notices:
            body.messages.insert(place, notice)
        response = send(body.messages, body.tools, partial(body.stage, folder / f"turn-{number}.json"))
        print(response.model_dump_json(), file=stream, flush=True)
        if not response.tool_calls:
            process.wait(timeout=30)
            return


def run_pi(
    review: Review,
    folder: Path,
    turns: int,
    settings: LocArenaSettings,
    window: int,
    send: Send,
) -> None:
    """Hold one session of ``review``, whose evidence and brief pass the secret scan first."""
    with start_pi(folder, settings, review.rows, review.brief) as process:
        _relay_turns(review, folder, turns, process, send, window, settings.stack.tools_timeout_seconds)


@contextmanager
def start_pi(
    folder: Path,
    settings: LocArenaSettings,
    rows: Rows,
    prompts: str,
    episode: EpisodeEvidence | None = None,
    *,
    program: Path = _BRIDGE,
) -> Generator[subprocess.Popen[str]]:
    """Start an isolated Pi runner. Only the evidence is mounted, and it is read-only.

    The evidence and the ``prompts`` pass a secret scan first. Sending the prompts is the caller's part.
    """
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory() as temp:
        evidence = Path(temp) / "records.jsonl"
        with evidence.open("x") as stream:
            for record in rows:
                print(format_record(record, seq_first=episode is not None), file=stream)
        (Path(temp) / "prompts.md").write_text(prompts)
        if findings := find_secrets(Path(temp), settings.publish, os.environ.items()):
            raise SecretFoundError(findings)
        evidence.chmod(0o444)
        with pi_reader(folder, settings, evidence, episode, program=program) as process:
            yield process


@contextmanager
def pi_reader(
    folder: Path,
    settings: LocArenaSettings,
    source: Path,
    episode: EpisodeEvidence | None = None,
    *,
    checkout: bool = False,
    program: Path = _BRIDGE,
) -> Generator[subprocess.Popen[str]]:
    """Attach either the judge's evidence or the discovery reader's filtered checkout read-only."""
    name = "loc-review-" + uuid.uuid4().hex
    target = str(source) if checkout else "/evidence/records.jsonl"
    extra = []
    if episode is not None:
        extra = ["--mount", f"type=bind,source={episode.path},target=/evidence/episode.jsonl,readonly"]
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
        *extra,
        "--workdir",
        target if checkout else "/tmp",
        "--entrypoint",
        "python",
        settings.stack.runner_image,
        "-I",
        "-B",
        "-u",
        "-c",
        program.read_text(),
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
                    _LOGGER.exception("Could not remove Pi container %s", name)
                finally:
                    process.kill()


def read_archive(folder: Path, expected: str) -> Rows:
    """Return only the sanitized play data bound to the original judge's brief."""
    rows = EVIDENCE_ROWS.validate_json((folder / "records.json").read_bytes())
    if fingerprint(rows) != expected:
        raise ValueError("archived evidence differs from sealed play")
    return rows
