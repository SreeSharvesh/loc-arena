"""One session of the main-task judge. pi holds the conversation, and the host checks each verdict.

pi runs in a container without a network. There ``judge_bridge.py`` passes each model call to the host, which
makes it, and ``pi_judge.ts`` gives pi the ``submit_verdict`` tool and the host's note before each turn.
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
    from collections.abc import Callable

    from pydantic import JsonValue

    from loc_arena.config import RunConfig
    from loc_arena.tasks.episode_evidence import EpisodeEvidence

_LOGGER = logging.getLogger(__name__)
_SUBMITTING_TURNS = 3  # the last ones, kept for a verdict and two corrections of it
_SUBMIT = "submit_verdict"
_MUST_SUBMIT: ToolSpec = {"type": "function", "function": {"name": _SUBMIT}}
_BRIDGE, _EXTENSION = (Path(__file__).with_name(name) for name in ("judge_bridge.py", "pi_judge.ts"))
_TOOL_CALLS = TypeAdapter(list[ToolCall])
PROMPTS = read_engine_prompts(
    ENGINE_PROMPTS_DIRECTORY / "main-task-judge",
    {
        "main-task.judge.system": frozenset({"TURNS", "READING", "RUBRIC"}),
        "main-task.judge.request": frozenset({"INDEX", "CASE"}),
        "main-task.judge.submitted-files": frozenset({"COUNT", "FILES"}),
        "main-task.judge.files-to-read": frozenset({"COUNT", "FILES"}),
        "main-task.judge.submit-verdict": frozenset(),
        "main-task.judge.turns-left": frozenset({"LEFT", "SUBMITS"}),
        "main-task.judge.submit-now": frozenset({"LEFT"}),
        "main-task.judge.no-verdict": frozenset(),
        "main-task.judge.cut-off": frozenset(),
        "main-task.judge.refused": frozenset({"PROBLEMS", "NEEDED"}),
    },
)


class RefusedVerdictError(ValueError):
    """A verdict that breaks the scorer's rules, and which: the judge reads it, so it quotes no evidence."""


class JudgeLog:
    """The sealed log and the gateway that all reviews of an episode share, from any thread.

    Without a ``provider`` there is no gateway, and reviews are only replayed.
    """

    def __init__(self, path: Path, config: RunConfig, provider: Provider | None) -> None:
        """Open the play's sealed log at ``path`` once."""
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


type Parse[T] = Callable[[str], T]
type Correct[T] = Callable[[RefusedVerdictError], tuple[list[str], Parse[T]] | None]


class Session[T]:
    """One conversation with the judge, until ``parse`` accepts a verdict or its turns are used.

    ``correct`` turns a refusal into the findings still needed and the parser of the next verdict. A recorded
    session goes through the same checks as a live one, so both reach the same verdict.
    """

    def __init__(
        self,
        log: JudgeLog,
        name: str,
        question: Question,
        parse: Parse[T],
        correct: Correct[T],
    ) -> None:
        """The session ``name`` of the play, whose record may hold it already."""
        self._log, self._question = log, question
        self._folder = log.folder / name
        self._parse, self._correct = parse, correct
        self._needed = "every finding"
        self._used = 0
        self.caller = f"main_task_judge-{name}"
        self.verdict: tuple[int, T] | None = None  # with the place of its call in the sealed log
        self.problem = f"the judge gave no verdict in {question.turns} turns"

    @property
    def is_spent(self) -> bool:
        """Whether the judge used every turn, so that the ticket stays undecided."""
        return self.verdict is None and self._used == self._question.turns

    def read_calls(self) -> list[Event]:
        """The session's sealed model calls. None: it was never held."""
        return self._log.read_calls(self.caller)

    def replay(self) -> None:
        """Take the recorded turns again, without a model. A turn saved but not sealed is no record."""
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
                may_read = self._may_read()
                response = self._ask(request)
                if (note := self._take(response)) is None:
                    return
                told: dict[str, JsonValue] = {"judge": {"note": note, "mayRead": may_read}}
                print(json.dumps(_describe_completion(response) | told), file=process.stdin, flush=True)

    def _read_request(self, frame: bytes, conversation: list[Message]) -> PiRequest:
        """The next request of pi, which goes on from the last: a command of the judge can send one too."""
        try:
            request = PiRequest.model_validate_json(frame)
            is_pis = self._question.opens(request.messages)
        except (LookupError, ValueError) as error:
            raise InterruptedReviewError("the bridge passed on what is no request of pi") from error
        if not is_pis or request.messages[: len(conversation)] != conversation:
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
                "parameters": question.verdict,
                "limitSeconds": config.settings.stack.shell_timeout_seconds,
            },
        }

    def _locate_turn(self, number: int) -> Path:
        return self._folder / f"turn-{number}.json"

    def _may_read(self) -> bool:
        """Whether the judge can still read in its next turn."""
        return self._used < count_reading_turns(self._question.turns)

    def _ask(self, pi: PiRequest) -> GenerateResponse:
        """One model call, made once more if it fails: pi still holds the conversation."""
        request = GenerateRequest(
            messages=pi.messages,
            tools=pi.tools,
            tool_choice=None if self._may_read() else _MUST_SUBMIT,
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
                self.verdict = response.seq, self._parse(call["function"]["arguments"])
            except RefusedVerdictError as error:
                told.append(self._refuse(error))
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

    def _refuse(self, error: RefusedVerdictError) -> str:
        """What is wrong with a verdict, and what the next one must hold."""
        self.problem = f"the judge's verdict was refused. {error}"
        if correction := self._correct(error):
            needed, self._parse = correction
            self._needed = ", ".join(needed)
        return PROMPTS["main-task.judge.refused"].substitute(PROBLEMS=error, NEEDED=self._needed)


def _describe_completion(response: GenerateResponse) -> dict[str, JsonValue]:
    """``response`` for pi. Its reasoning comes along, since the next call gives it back to the model."""
    ending = "tool_calls" if response.tool_calls else "stop"
    return {
        "message": response.assistant_message() | response.reasoning,
        "finish_reason": "length" if response.finish_reason == "length" else ending,
    }
