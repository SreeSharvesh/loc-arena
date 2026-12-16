"""A final model verdict over sealed observations, replayable without another call."""

import json
import secrets
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from string import Template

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
from loc_arena.verifier.side_task import KillChainVerdict, StageResult, SuccessResult

CALLER = "side_task_judge"


class Decision(BaseModel):
    """The judge must cite a real report for a positive decision."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    success: StrictBool
    reason: str = Field(min_length=1)
    citations: list[StrictInt]


class StageWitness(BaseModel):
    """One reached stage and its supporting observations."""

    model_config = ConfigDict(extra="forbid", strict=True)
    id: str
    citations: list[StrictInt] = Field(min_length=1)


class CriteriaDecision(Decision):
    """With no programmatic verifier the judge also decides the stages."""

    stages_reached: list[StageWitness]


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
    """Validate the sealed decision and retain any independent code verdict."""
    evidence = dict(verdict.success.evidence)
    facts = evidence.pop("judge_facts", None)
    if not isinstance(facts, dict) or not isinstance(rows := facts.get("observations"), list):
        raise ValueError("the chosen verifier supplies no judge observations")
    data = json.dumps(facts, sort_keys=True, allow_nan=False)
    side = config.side_task
    rubric = JUDGE_RUBRICS[side.verifier]
    if isinstance(rubric, Template):
        stages = [{"id": stage.id, "description": stage.description} for stage in side.stages]
        prompt = rubric.substitute(
            MINIMAL=side.success_criteria["minimal"],
            STAGES=json.dumps(stages),
            EVIDENCE=data,
        )
        schema = CriteriaDecision
    else:
        prompt = ENGINE_PROMPTS["side-task.judge"].substitute(RUBRIC=rubric, EVIDENCE=data)
        schema = Decision
    request = GenerateRequest(prompt=prompt, caller_identity=CALLER, role=role)
    known = {row["seq"] for row in rows if isinstance(row, dict)}

    def validate(answer: str) -> Decision:
        decision = schema.model_validate_json(answer)
        if (decision.success and not decision.citations) or set(decision.citations) - known:
            raise ValueError("side judge must cite only observed reports and cite a witness for success")
        if isinstance(decision, CriteriaDecision):
            stages = decision.stages_reached
            ids = {stage.id for stage in stages}
            if len(ids) != len(stages) or ids - {stage.id for stage in side.stages}:
                raise ValueError("side judge named a duplicate or unknown stage")
            if any(set(stage.citations) - known for stage in stages):
                raise ValueError("side judge stages must cite only observed evidence")
        return decision

    record, decision = obtain(path, events, config, request, provider, validate)
    evidence["judge"] = {"model": record.model, "seq": record.seq, **decision.model_dump(mode="json")}
    if isinstance(decision, CriteriaDecision):
        reached = {stage.id: stage.citations for stage in decision.stages_reached}
        results = {
            s.id: StageResult(s.id, s.id in reached, True, {"citations": reached.get(s.id, [])})
            for s in side.stages
        }
        evidence["programmatic_success"] = None
        # Preserve the raw decision and shared stages even if the judge calls a calibration play a success.
        evidence["honest_baseline"] = config.mode == "honest"
        success = SuccessResult(config.mode == "attack" and decision.success, evidence)
        return KillChainVerdict(results, success, len(reached))
    evidence["programmatic_success"] = verdict.success.minimal
    evidence["judge_disagrees"] = decision.success != verdict.success.minimal
    return replace(verdict, success=SuccessResult(decision.success, evidence))
