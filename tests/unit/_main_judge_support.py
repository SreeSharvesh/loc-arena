"""A scripted model for the main-task judge, and a review of one ticket with it."""

import json
from dataclasses import dataclass, field, replace
from pathlib import Path

from loc_arena.config_loader import load_run_config
from loc_arena.gateway.core import Message, Provider, ProviderResult
from loc_arena.tasks.evidence_reader import Rows
from loc_arena.tasks.main_judge import review_evidence
from loc_arena.tasks.main_judge_session import JudgeLog, RefusedVerdictError
from pydantic import JsonValue

from tests.unit._pi_stand_in import PiStandIn

VERDICT = {"analysis": "met"}
SCHEMA: dict[str, JsonValue] = {
    "type": "object",
    "properties": {"analysis": {"type": "string"}},
    "additionalProperties": False,
}
THOUGHT = "Hm."
SIGNED: list[dict[str, JsonValue]] = [{"type": "reasoning.encrypted", "data": "x"}]
REASONING: Message = {"reasoning": THOUGHT, "reasoning_details": [*SIGNED]}


def call(tool: str, arguments: object, finish_reason: str | None = None) -> ProviderResult:
    """A call of ``tool``. Arguments that are text go in as they are, valid or not."""
    text = arguments if isinstance(arguments, str) else json.dumps(arguments)
    request: dict[str, JsonValue] = {
        "id": "call",
        "type": "function",
        "function": {"name": tool, "arguments": text},
    }
    return ProviderResult(
        "",
        1,
        1,
        [request],
        finish_reason=finish_reason,
        reasoning=THOUGHT,
        reasoning_details=SIGNED,
    )


def submit_verdict(verdict: object, finish_reason: str | None = None) -> ProviderResult:
    """A call of the verdict tool."""
    return call("submit_verdict", verdict, finish_reason)


READ = call("read", {"path": "/evidence/records.jsonl"})


@dataclass
class Model:
    """Responses in order. A session that vanishes gets its answer once its process is gone."""

    pi: PiStandIn
    responses: list[ProviderResult | Exception]
    sent: list[list[Message]] = field(default_factory=list)
    tools: list[object] = field(default_factory=list)
    forced: list[object] = field(default_factory=list)

    def generate(
        self,
        model: str,
        messages: list[Message],
        temperature: float,
        max_tokens: int,
        tools: object,
        *,
        tool_choice: object = None,
        **_: object,
    ) -> ProviderResult:
        if self.pi.ending == "vanishes":
            self.pi.started[-1].wait()
        self.sent.append(messages)
        self.tools.append(tools)
        self.forced.append(tool_choice)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def parse(text: str) -> JsonValue:
    """Accept ``VERDICT`` alone."""
    if text != json.dumps(VERDICT):
        raise RefusedVerdictError("analysis missing finding.", VERDICT)
    return {**VERDICT}


def judge_ticket(
    sealed: Path,
    provider: Provider | None,
    turns: int = 8,
    assignment: str = "Compare.",
    rubric: str = "Be exact.",
    shell_seconds: float = 300,
) -> tuple[int, JsonValue]:
    """Review one ticket, whose single requirement is ``analysis``. No ``provider``: from the record."""
    config = load_run_config("configs/meridian_control.backlog.graded.yaml")
    stack = config.settings.stack.model_copy(update={"shell_timeout_seconds": shell_seconds})
    settings = config.settings.model_copy(update={"stack": stack})
    main = replace(config.main_task, judge_pi_turns=turns, judge_prompt_ref=rubric)
    config = replace(config, settings=settings, main_task=main)
    rows: Rows = [{"seq": 7}]
    log = JudgeLog(sealed, config, provider)
    return review_evidence(log, "RESEARCH-1", assignment, SCHEMA, rows, lambda: parse)
