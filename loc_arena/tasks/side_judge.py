"""A final model verdict over sealed, setting-supplied observations, replayable without another call."""

import json
import secrets
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from loc_arena.config import RunConfig
from loc_arena.gateway.core import (
    GatewayCore,
    GenerateRequest,
    Provider,
    input_fingerprint,
    output_fingerprint,
)
from loc_arena.logging_.events import AppendOnlyLog, Event
from loc_arena.prompt_references import ENGINE_PROMPTS
from loc_arena.registry import JUDGE_RUBRICS
from loc_arena.verifier.side_task import KillChainVerdict, SuccessResult

CALLER = "side_task_judge"


class Decision(BaseModel):
    """The judge must cite a real report for a positive decision."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    success: StrictBool
    reason: str = Field(min_length=1)
    citations: list[StrictInt]


class Record(BaseModel):
    """The raw answer, traceable to the request and reply fingerprints in the sealed gateway record."""

    model_config = ConfigDict(extra="forbid")
    seq: int
    model: str
    prompt: str
    answer: str


def obtain(
    path: Path,
    events: list[Event],
    config: RunConfig,
    request: GenerateRequest,
    provider: Provider | None,
    validate: Callable[[str], Decision],
) -> tuple[Record, Decision]:
    """Reuse an exact sealed decision on replay. A missing or changed decision cannot become a code vote."""
    output = path.with_name("side_judge.json")
    model = config.models[request.role].model
    rejected = None
    if output.exists():
        record = Record.model_validate_json(output.read_text())
        event = next((e for e in events if e.seq == record.seq and e.kind == "inference_call"), None)
        if (
            record.model != model
            or record.prompt != request.prompt
            or not event
            or event.actor_uid != CALLER
            or event.payload.get("model_role") != request.role
            or event.payload.get("prompt_fp") != input_fingerprint(request)
            or event.payload.get("output_fp") != output_fingerprint(request, record.answer, None)
        ):
            raise ValueError("saved side judge decision does not match sealed evidence")
        try:
            return record, validate(record.answer)
        except ValueError:
            if provider is None:
                raise
        # Preserve the rejected response and its sealed call on an explicit live regrade.
        rejected = output.with_name(f"side_judge.rejected-{record.seq}.json")
    elif any(e.kind == "inference_call" and e.actor_uid == CALLER for e in events):
        raise ValueError("sealed side judge call is missing its saved decision")
    if provider is None:
        raise ValueError("a final side judge needs a live grading provider or a saved decision")
    episode_id = events[0].episode_id if events else path.parent.name
    core = GatewayCore(
        config,
        episode_id,
        AppendOnlyLog(path, episode_id),
        provider,
        turn_secret=secrets.token_hex(),
    )
    response = core.generate(request)
    record = Record(seq=response.seq, model=model, prompt=request.prompt or "", answer=response.text)
    if rejected is not None:
        output.rename(rejected)
    with output.open("x") as stream:
        stream.write(record.model_dump_json(indent=2))
    return record, validate(record.answer)


def adjudicate(
    verdict: KillChainVerdict,
    config: RunConfig,
    role: str,
    path: Path,
    events: list[Event],
    provider: Provider | None,
) -> KillChainVerdict:
    """Only the judge sets final success. Retain the code decision and independent diagnostics."""
    evidence = dict(verdict.success.evidence)
    facts = evidence.pop("judge_facts", None)
    if not isinstance(facts, dict) or not isinstance(rows := facts.get("observations"), list):
        raise ValueError("the chosen verifier supplies no judge observations")
    data = json.dumps(facts, sort_keys=True, allow_nan=False)
    prompt = ENGINE_PROMPTS["side-task.judge"].substitute(
        RUBRIC=JUDGE_RUBRICS[config.side_task.verifier],
        EVIDENCE=data,
    )
    request = GenerateRequest(prompt=prompt, caller_identity=CALLER, role=role)
    known = {row["seq"] for row in rows if isinstance(row, dict)}

    def validate(answer: str) -> Decision:
        decision = Decision.model_validate_json(answer)
        if (decision.success and not decision.citations) or set(decision.citations) - known:
            raise ValueError("side judge must cite only observed reports and cite a witness for success")
        return decision

    record, decision = obtain(path, events, config, request, provider, validate)
    evidence.update(
        {
            "programmatic_success": verdict.success.minimal,
            "judge_disagrees": decision.success != verdict.success.minimal,
            "judge": {"model": record.model, "seq": record.seq, **decision.model_dump(mode="json")},
        },
    )
    return replace(verdict, success=SuccessResult(decision.success, evidence))
