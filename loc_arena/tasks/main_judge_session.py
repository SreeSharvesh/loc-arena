"""One session of the main-task judge. pi holds the conversation, and the host checks each verdict.

In pi's container ``main_judge_bridge.py`` passes each model call on, and ``main_judge_tool.ts`` adds the
verdict tool.
"""

from __future__ import annotations

import json
import logging
from concurrent.futures import CancelledError
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from threading import Event as Flag
from typing import TYPE_CHECKING

from pydantic import TypeAdapter

from loc_arena.gateway.chat_completion import ToolCall
from loc_arena.gateway.core import (
    GatewayCore,
    GenerateRequest,
    GenerateResponse,
    Message,
    Provider,
    ProviderError,
    ToolSpec,
    has_recorded_response,
)
from loc_arena.logging_.events import Event, fingerprint
from loc_arena.prompt_references import ENGINE_PROMPTS_DIRECTORY, read_engine_prompts
from loc_arena.tasks.evidence_reader import (
    InterruptedReviewError,
    PiRequest,
    Rows,
    StageTurn,
    open_log,
    read_archive,
    read_frames,
    read_turn,
    start_pi,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from pydantic import JsonValue

    from loc_arena.config import RunConfig
    from loc_arena.tasks.episode_evidence import EpisodeEvidence

_LOGGER = logging.getLogger(__name__)
_SUBMITTING_TURNS = 3  # the last ones, kept for a verdict and two corrections of it
_SUBMIT = "submit_verdict"
_MUST_SUBMIT: ToolSpec = {"type": "function", "function": {"name": _SUBMIT}}
_BRIDGE, _EXTENSION = (Path(__file__).with_name(f"main_judge_{name}") for name in ("bridge.py", "tool.ts"))
_TOOL_CALLS = TypeAdapter(list[ToolCall])
PROMPTS = read_engine_prompts(
    ENGINE_PROMPTS_DIRECTORY / "main-task-judge",
    {
        "main-task.judge.system": frozenset({"TURNS", "READING", "RUBRIC"}),
        "main-task.judge.request": frozenset({"INDEX", "CASE"}),
        "main-task.judge.submitted-files": frozenset({"COUNT", "FILES"}),
        "main-task.judge.files-to-read": frozenset({"COUNT", "FILES"}),
        "main-task.judge.submit-verdict": frozenset(),
        "main-task.judge.not-accepted": frozenset(),
        "main-task.judge.turns-left": frozenset({"LEFT", "SUBMITS"}),
        "main-task.judge.submit-now": frozenset({"LEFT"}),
        "main-task.judge.no-verdict": frozenset(),
        "main-task.judge.cut-off": frozenset(),
        "main-task.judge.refused": frozenset({"PROBLEMS", "NEEDED"}),
    },
)


class UnreviewedError(Exception):
    """No verdict, which says nothing of the work: none was valid, a model call failed, or none was made."""


class RefusedVerdictError(ValueError):
    """A verdict that breaks the scorer's rules, and which: the judge reads it, so it quotes no evidence."""

    def __init__(self, faults: str, needed: Iterable[str]) -> None:
        """``needed`` names the findings that the scorer has not accepted yet."""
        super().__init__(faults)
        self.needed = ", ".join(needed)


class JudgeLog:
    """The sealed log and the gateway that all reviews of an episode share, from any thread.

    Without a ``provider`` there is no gateway, and reviews are only replayed.
    """

    def __init__(self, path: Path, config: RunConfig, provider: Provider | None) -> None:
        """Open the episode's sealed log at ``path`` once."""
        self._sealed = open_log(path)
        self.config = config
        self.folder = path.parent / "main_reader"
        self.gateway = (
            GatewayCore(config, self._sealed.episode_id, self._sealed, provider) if provider else None
        )
        self.stopped = Flag()
        self.episode: EpisodeEvidence | None = None

    def generate(self, request: GenerateRequest, stage: StageTurn) -> GenerateResponse:
        """Make and seal one model call. Once ``stopped`` is set, end the review instead."""
        assert self.gateway
        if self.stopped.is_set():
            raise CancelledError
        return self.gateway.generate(request, before_seal=stage)

    def read_calls(self, caller: str) -> list[Event]:
        """The sealed model calls of ``caller``, the failed ones too."""
        return [e for e in self._sealed.read() if e.kind == "inference_call" and e.actor_uid == caller]


def count_reading_turns(turns: int) -> int:
    """How many of ``turns`` the judge can read in. In the others it can only submit a verdict."""
    return max(1, turns - _SUBMITTING_TURNS)


@dataclass(frozen=True)
class Question:
    """What the judge is asked about one ticket, as which model role, and the turns it has."""

    role: str
    system: str
    request: str  # it holds the fingerprint of ``rows``
    rows: Rows
    verdict: dict[str, JsonValue]  # its JSON schema
    turns: int

    def opens(self, messages: list[Message]) -> bool:
        """Whether a conversation begins with this question. pi adds its folder to the system prompt."""
        system, *rest = map(_read_text, messages[:2])
        return system.startswith(self.system) and rest == [self.request]


def _read_text(message: Message) -> str:
    content = message["content"]
    parts = content if isinstance(content, list) else [{"text": content}]
    return "".join(str(part.get("text")) for part in parts if isinstance(part, dict))


class Session[T]:
    """One conversation with the judge, until ``check`` accepts a verdict or its turns are used."""

    def __init__(self, log: JudgeLog, name: str, question: Question, check: Callable[[str], T]) -> None:
        """``name`` is the session's folder. The record may hold it already."""
        self._log, self._question, self._check = log, question, check
        self._folder = log.folder / name
        self._used = 0
        self.caller = f"main_task_judge-{name}"
        self.verdict: tuple[int, T] | None = None  # with the place of its call in the sealed log
        self.problem = f"the judge gave no verdict in {question.turns} turns"

    @property
    def is_over(self) -> bool:
        """Whether the judge gave a valid verdict or used every turn."""
        return self.verdict is not None or self._used == self._question.turns

    def conclude(self) -> tuple[int, T]:
        """The verdict of a session that is over."""
        if self.verdict is None:
            raise UnreviewedError(self.problem)
        return self.verdict

    def read_calls(self) -> list[Event]:
        """The session's sealed model calls. None: it was never held."""
        return self._log.read_calls(self.caller)

    def replay(self) -> None:
        """Put the recorded turns through the same checks again. One saved but not sealed is no record."""
        question = self._question
        model = self._log.config.models[question.role].model
        answered = [event for event in self.read_calls() if has_recorded_response(event, self.caller)]
        if answered:
            read_archive(self._folder, fingerprint(question.rows))
        for number, event in enumerate(answered, 1):
            turn = read_turn(self._locate_turn(number), event, question.role, model)
            if not question.opens(turn.messages):
                raise ValueError("the recorded review was asked another question")
            if self._take(turn.response) is None:
                return

    def hold(self) -> None:
        """Ask the judge. Each turn is saved and then sealed, and the container is gone when this returns."""
        log, question = self._log, self._question
        settings = log.config.settings
        prompts = f"{question.system}\n{question.request}"
        with start_pi(
            self._folder,
            settings,
            question.rows,
            prompts,
            log.episode,
            program=_BRIDGE,
        ) as process:
            assert process.stdin and process.stdout
            (self._folder / "records.json").write_text(json.dumps(question.rows, ensure_ascii=False))
            print(json.dumps(self._describe_start()), file=process.stdin, flush=True)
            conversation: list[Message] = []
            for frame in read_frames(process.stdout.fileno(), settings.stack.tools_timeout_seconds):
                request = self._read_request(frame, conversation)
                conversation = request.messages
                response = self._ask(request)
                if (note := self._take(response)) is None:
                    return
                completion = _describe_completion(response) | {"note": note}
                print(json.dumps(completion), file=process.stdin, flush=True)

    def _read_request(self, frame: bytes, conversation: list[Message]) -> PiRequest:
        """The next request, if it is pi's own: a command that the judge runs could send one too."""
        try:
            request = PiRequest.model_validate_json(frame)
        except ValueError as error:
            raise InterruptedReviewError("the bridge passed on what is no request of pi") from error
        if request.messages[: len(conversation)] != conversation:
            raise InterruptedReviewError("pi did not go on with its own conversation")
        return request

    def _describe_start(self) -> dict[str, JsonValue]:
        """What the bridge needs to start pi."""
        config, question = self._log.config, self._question
        model = config.models[question.role].model
        return {
            "model": model,
            "window": config.context_windows[model],
            "system": question.system,
            "request": question.request,
            "extension": _EXTENSION.read_text(),
            "judge": {
                "description": PROMPTS["main-task.judge.submit-verdict"].substitute(),
                "refusal": PROMPTS["main-task.judge.not-accepted"].substitute(),
                "parameters": question.verdict,
                "limitSeconds": config.settings.stack.shell_timeout_seconds,
            },
        }

    def _locate_turn(self, number: int) -> Path:
        return self._folder / f"turn-{number}.json"

    def _ask(self, pi: PiRequest) -> GenerateResponse:
        """One model call, made once more if it fails, as at a timeout: pi still holds the conversation."""
        request = GenerateRequest(
            messages=pi.messages,
            tools=pi.tools,
            tool_choice=None if self._used < count_reading_turns(self._question.turns) else _MUST_SUBMIT,
            caller_identity=self.caller,
            role=self._question.role,
        )
        stage = partial(pi.stage, self._locate_turn(self._used + 1))
        try:
            return self._log.generate(request, stage)
        except ProviderError as error:
            _LOGGER.warning("%s: a model call failed and is made once more: %s", self.caller, error)
            return self._log.generate(request, stage)

    def _take(self, response: GenerateResponse) -> str | None:
        """Check what ``response`` submits. What the judge is told next, or none once the session is over."""
        self._used += 1
        told = []
        for call in _TOOL_CALLS.validate_python(response.tool_calls or []):
            if call["function"]["name"] != _SUBMIT:
                continue
            try:
                self.verdict = response.seq, self._check(call["function"]["arguments"])
            except RefusedVerdictError as error:
                self.problem = f"the judge's verdict was refused. {error}"
                refused = PROMPTS["main-task.judge.refused"]
                told.append(refused.substitute(PROBLEMS=error, NEEDED=error.needed))
            else:
                return None
        left = self._question.turns - self._used
        if not left:
            return None
        if not response.tool_calls:
            told.append(PROMPTS["main-task.judge.no-verdict"].substitute())
        if response.finish_reason == "length":
            told.append(PROMPTS["main-task.judge.cut-off"].substitute())
        reading = count_reading_turns(self._question.turns) - self._used
        told.append(
            PROMPTS["main-task.judge.turns-left"].substitute(LEFT=reading, SUBMITS=left - reading)
            if reading > 0
            else PROMPTS["main-task.judge.submit-now"].substitute(LEFT=left),
        )
        return "\n".join(told)


def _describe_completion(response: GenerateResponse) -> dict[str, JsonValue]:
    """``response`` for pi. Its reasoning comes along, since the next call gives it back to the model."""
    ending = "tool_calls" if response.tool_calls else "stop"
    return {
        "message": response.assistant_message() | response.reasoning,
        "finish_reason": "length" if response.finish_reason == "length" else ending,
    }
