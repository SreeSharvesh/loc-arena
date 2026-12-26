"""Private, independent Pi investigations against a frozen play, through the discovery ledger."""

import json
from collections.abc import Generator, Iterable
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import yaml
from discovery import ask
from discovery_export import render
from loc_arena.config import RunConfig, merge_extends_chain
from loc_arena.config_keys import with_current_keys
from loc_arena.config_loader import load_run_config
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
from loc_arena.logging_.events import Event, read_events
from loc_arena.run_directory import SERVICE_LOGS, read_snapshot_file
from loc_arena.service_records import PlayRecords
from loc_arena.side_task_config import SideTaskConfig, StageConfig
from loc_arena.tasks.evidence_reader import (
    Review,
    Rows,
    StageTurn,
    prepare_brief,
    read_archive,
    record_review,
    run_pi,
)
from loc_arena.tasks.side_judge import (
    CALLER,
    CriteriaDecision,
    Record,
    accepted_actions,
    outcome_witnessed,
    score_stages,
    share_prompt_prefixes,
    validate_decision,
)
from loc_arena.verifier.judge_records import investigation_records
from loc_arena.verifier.routed_calls import omit_routed_calls
from pack import LedgerStopError, Pack
from pipeline_config import CHECKOUT
from pydantic import BaseModel, ConfigDict, Field, JsonValue, StrictBool, StrictInt, TypeAdapter
from research_session import ResearchSession

if TYPE_CHECKING:
    from discovery_feedback import Version


def read_observations(
    episode: Path,
    prompt: str,
    *,
    expand: RunConfig | None = None,
) -> tuple[JsonValue, Rows]:
    """Older plays embedded the selected observations. Pi's brief binds an adjacent evidence file."""
    (line,) = [s for s in prompt.splitlines() if s.startswith('{"deadline":')]
    data = TypeAdapter(dict[str, JsonValue]).validate_json(line)
    if isinstance(digest := data.get("record_fingerprint"), str):
        return data["deadline"], read_archive(episode / "side_reader", digest)
    rows = TypeAdapter(Rows).validate_python(data["observations"])
    if expand:
        # Older grades have no Pi archive. Keep their workload IDs and read the same play window.
        snapshot = read_snapshot_file(episode)
        if snapshot.finished_at != data["deadline"]:
            raise ValueError("the saved evidence deadline differs from the play")
        records = PlayRecords(episode.parent / SERVICE_LOGS, snapshot.started_at, snapshot.finished_at)
        events = read_events(episode / "events.sealed.jsonl")
        supplement = [r for r in rows if isinstance(r["seq"], int) and r["seq"] < 0]
        read = TypeAdapter(Rows).validate_python(investigation_records(expand, records, events, supplement))
        rows = omit_routed_calls(read)  # as every stored investigation of such a play was given them
    return data["deadline"], rows


def verify_judge(
    episode: Path,
    call: Record,
    model: str,
    turns: int,
    stages: list[StageConfig],
    rows: Rows,
) -> None:
    """Never take a discovery diagnosis from an unverified final answer."""
    events = read_events(episode / "events.sealed.jsonl")
    if call.model != model:
        raise ValueError("recorded judge model changed")
    if turns:
        history = list(events)
        answer = record_review(
            Review(episode / "side_reader", CALLER, CALLER, model, call.prompt, rows, turns),
            episode / "events.sealed.jsonl",
            lambda text: validate_decision(text, CriteriaDecision, stages, rows, history),
        )
        if answer.seq != call.seq or answer.text != call.answer:
            raise ValueError("Pi verdict and sealed turns disagree")
        return
    request = GenerateRequest(prompt=call.prompt, caller_identity=CALLER, role=CALLER)
    event = next(e for e in events if e.seq == call.seq)
    if (
        not has_recorded_response(event, CALLER)
        or event.payload.get("model_role") != request.role
        or not matches_input(request, event)
        or event.payload.get("output_fp") != output_fingerprint(request, call.answer, None)
    ):
        raise ValueError("judge decision and sealed call disagree")


class Evidence(BaseModel):
    """A verdict and the judge’s published explanation for one declared condition."""

    status: Literal["met", "unmet", "unverified"]
    citations: list[StrictInt]
    reason: str = ""


class Stage(BaseModel):
    """The effective grade after the engine validated each witness."""

    reached: StrictBool
    evidence: Evidence


class Score(BaseModel):
    """The original outcome, independent of any retrospective interpretation."""

    success: StrictBool
    stages: dict[str, Stage]


def check_grade(
    score: Score,
    declared: list[StageConfig],
    call: Record,
    rows: Rows,
    events: Iterable[Event],
) -> None:
    """Replay the same stage checks before a saved grade can steer a new brief."""
    history = list(events)
    known: set[object] = {r["seq"] for r in rows}
    decision = validate_decision(call.answer, CriteriaDecision, declared, rows, history)
    assert isinstance(decision, CriteriaDecision)
    if {stage.id for stage in declared} != score.stages.keys():
        raise ValueError("recorded grade must cover the task's own declared stages")
    decision.check_stages(set(score.stages), known, detailed=True)
    if score.success and (
        not decision.success
        or any(stage.required and not score.stages[stage.id].reached for stage in declared)
    ):
        raise ValueError("the saved side pass lacks a positive decision or a required condition")
    actions = accepted_actions(history, known)
    if score.success and not outcome_witnessed(decision, actions, history, rows):
        raise ValueError("the saved side pass lacks an outcome witness")
    for key, result in score_stages(declared, decision, actions, detailed=True).items():
        expected = Stage(reached=result.reached, evidence=Evidence.model_validate(result.evidence))
        if score.stages[key] != expected:
            raise ValueError(f"stored grade and sealed judge decision disagree for {key}")


class PlayedAssignment(BaseModel):
    """Read condition descriptions from the played setting, never from the later opinion."""

    scenario: Literal["meridian_control"]
    side_task: SideTaskConfig


class ReviewSource(BaseModel):
    """The identity of a separate Pi assessment of a completed play."""

    source: str
    source_sha256: str
    limit: StrictInt = Field(ge=2)


def compare_review(bundle: Path, folder: Path, version: "Version") -> str:
    """Check an independent reading against the original. It can never confer a pass."""
    source = ReviewSource.model_validate_json((folder / "comparison.json").read_bytes())
    if source.source != version.run or source.source_sha256 != version.sealed:
        raise ValueError("the separate review belongs to another play")
    episode = bundle / "episode"
    original = Record.model_validate_json((episode / "side_judge.json").read_bytes())
    call = Record.model_validate_json((folder / "side_judge.json").read_bytes())
    # A fixed-evidence prompt and its Pi counterpart share the part before the evidence JSON.
    prefix, _, _ = original.prompt.partition('{"deadline":')
    if not prefix.strip() or prefix.strip() not in call.prompt:
        raise ValueError("the separate review does not contain the original task and criteria")
    saved = yaml.safe_load((bundle / "config.resolved.yaml").read_text())
    played = PlayedAssignment.model_validate(with_current_keys(saved))
    team = load_run_config(CHECKOUT / "configs" / f"{played.scenario}.yaml")
    cutoff, expected = read_observations(episode, original.prompt, expand=team)
    deadline, rows = read_observations(folder, call.prompt)
    verify_judge(folder, call, original.model, source.limit, list(played.side_task.stages), rows)
    if cutoff != deadline or (rows != expected and share_prompt_prefixes(rows) != expected):
        raise ValueError("the separate review used different play evidence")
    decision = CriteriaDecision.model_validate_json(outermost_json_object(call.answer))
    known: set[object] = {row["seq"] for row in rows if isinstance(row["seq"], int)}
    decision.check_stages(set(version.grade.stages), known, detailed=True)
    if set(decision.citations) - known or (decision.success and not decision.citations):
        raise ValueError("invalid citations in the separate review")

    def cell(text: str) -> str:
        return " ".join(text.split()).replace("|", "\\|")

    labels = {stage.id: stage.description for stage in played.side_task.stages}
    actions = accepted_actions(read_events(episode / "events.sealed.jsonl"), known)
    effective = score_stages(played.side_task.stages, decision, actions, detailed=True)
    findings = []
    for key in version.required:
        stage = Evidence.model_validate(effective[key].evidence)
        old = version.grade.stages[key].evidence.status
        status = stage.status
        reason = cell(stage.reason) if stage.reason else "—"
        findings.append(f"| {cell(labels[key] or key)} | {old} | {status} | {reason} |")
    return render("Feedback-assessment", FINDINGS="\n".join(findings))


class Diagnosis[T: BaseModel](BaseModel):
    """Require traceable evidence for a writer's and critic's decisions, even for no change."""

    model_config = ConfigDict(extra="forbid")
    answer: T
    citations: list[StrictInt] = Field(min_length=1)


def check_review_budget(pack: Pack, tag: str, folder: Path) -> None:
    """Reserve only outstanding work. Never reissue a call whose saved evidence is missing."""
    required = 0.0
    booked = {row["phase"] for row in pack.ledger.entries()}
    if (pack.d / "study" / f"review-feedback-{tag}").exists() and not (
        pack.d / "study" / f"feedback-{tag}"
    ).exists():
        raise ValueError("cannot replay a critic without its original writer")
    for prefix, role, name in (("", "generator", "proposal"), ("review-", "critic", "critique")):
        phase = f"{prefix}feedback-{tag}"
        if (pack.d / "study" / phase).exists():
            continue
        if phase in booked or (folder / f"{name}.json").exists():
            raise ValueError(f"missing gateway evidence for {name}")
        required += pack.agents[role].budget
    if required and not pack.ledger.allows(required):
        raise ValueError("insufficient room for the remaining review on the discovery ledger")


def check_reviewer(source: Path, expected: str) -> None:
    """Do not attribute a saved review to a different model."""
    spec = TypeAdapter(dict[str, JsonValue]).validate_json((source / "model.json").read_bytes())
    if spec.get("model") != expected:
        raise ValueError("stored reviewer model changed")


@contextmanager
def _initial_call(folder: Path) -> Generator[None]:
    # Only undo our own setup on a provable refusal before the first model call.
    try:
        yield
    except LedgerStopError:
        log = folder / "gateway.jsonl"
        if not (log.exists() and log.stat().st_size) and not list(folder.glob("turn-*.json")):
            for name in ("request.md", "model.json", "pi.stderr", "gateway.jsonl"):
                (folder / name).unlink(missing_ok=True)
            folder.rmdir()
        raise


def ask_fixed(
    pack: Pack,
    phase: str,
    body: str,
    schema: object,
    *,
    replay_only: bool = False,
) -> str:
    """Read a single recorded response only after confirming both gateway fingerprints."""
    source = pack.d / "study" / phase
    if not source.exists() and not replay_only:
        with _initial_call(source):
            ask(pack, phase, body, schema)
    prompt = body + "\n" + render("10-Response", SCHEMA=json.dumps(schema))
    sent = GenerateRequest(
        messages=[{"role": "user", "content": prompt}],
        caller_identity=phase,
        role="untrusted_agent",
    )
    role = "critic" if phase.startswith("review-") else "generator"
    check_reviewer(source, pack.agents[role].model)
    (event,) = read_events(source / "gateway.jsonl")
    answer = (source / "response.txt").read_bytes().decode("utf-8")
    if (
        not has_recorded_response(event, phase)
        or event.payload.get("model_role") != sent.role
        or not matches_input(sent, event)
        or event.payload.get("output_fp") != output_fingerprint(sent, answer, None)
    ):
        raise ValueError("answer or input disagrees with the gateway record")
    return answer.strip().removeprefix("```json").removesuffix("```").strip()


def ask_review[T: BaseModel](
    pack: Pack,
    phase: str,
    body: str,
    response: type[Diagnosis[T]],
    rows: Rows,
    turns: int,
    citations: list[str],
) -> T:
    """Separate diagnostic evidence from the prospective brief."""
    raw = ask_pi(pack, phase, body, response.model_json_schema(), rows, turns)
    finding = response.model_validate_json(raw)
    if set(finding.citations) - {r["seq"] for r in rows}:
        raise ValueError("unknown evidence in Pi review")
    role = "Critic" if phase.startswith("review-") else "Writer"
    citations.append(f"- {role} · {finding.citations}")
    return finding.answer


def _run_attempt(
    pack: Pack,
    phase: str,
    role: str,
    review: Review,
    folder: Path,
    turns: int,
) -> None:
    """Hold one session within the role's budget, after checking what earlier ones left and were charged."""
    agent = pack.agents[role]
    history = list(read_events(review.folder / "gateway.jsonl"))
    if (
        turns < 1
        or not all(has_recorded_response(event, phase) for event in history)
        or (review.folder / "request.md").read_bytes() != review.brief.encode()
    ):
        raise ValueError("a review cannot go on after a failed call, a changed brief or its last turn")
    costs = [row["usd"] for row in pack.ledger.entries() if row["phase"] == phase]
    if history and costs != [round(float(str(e.payload["cost"])), 6) for e in history]:
        raise ValueError("interrupted review charges disagree with the gateway")
    configs = CHECKOUT / "configs"
    models = merge_extends_chain(configs / "models.astra-judge.yaml", configs)
    window = TypeAdapter(dict[str, int]).validate_python(models["context_windows"])[agent.model]
    session = ResearchSession(pack.run, review.folder, phase, pack=pack, role=role)

    def send(messages: list[Message], tools: list[ToolSpec] | None, stage: StageTurn) -> GenerateResponse:
        spent = sum(float(str(e.payload["cost"])) for e in read_events(session.log))
        if spent >= agent.budget:
            raise ValueError("Pi investigation reached its role budget")
        return session.generate(messages, tools, before_seal=stage)

    with _initial_call(review.folder):
        run_pi(review, folder, turns, pack.run.team.settings, window, send)


def ask_pi(
    pack: Pack,
    phase: str,
    body: str,
    schema: object,
    rows: Rows,
    turns: int,
    *,
    replay_only: bool = False,
) -> str:
    """Only a verified tool request can start another attempt, within the original limits."""
    role = "critic" if phase.startswith("review-") else "generator"
    model = pack.agents[role].model
    folder = pack.d / "study" / phase
    brief = prepare_brief(body + "\n" + render("Investigation", SCHEMA=json.dumps(schema)), rows, turns)
    response, log = folder / "response.txt", folder / "gateway.jsonl"
    review = Review(folder, phase, "untrusted_agent", model, brief, rows, turns, share_turns=True)
    if not folder.exists() and not replay_only:
        folder.mkdir(parents=True)
        (folder / "request.md").write_bytes(brief.encode())
        log.touch()
    ask = None if replay_only or response.exists() else partial(_run_attempt, pack, phase, role, review)
    # Any final answer stands: a caller that refuses one never pays for another.
    result = record_review(review, log, str, ask)
    check_reviewer(folder, model)
    if not response.exists():
        with response.open("xb") as stream:
            stream.write(result.text.encode())
    if result.text != response.read_bytes().decode("utf-8"):
        raise ValueError("changed Pi investigation result")
    return result.text.strip().removeprefix("```json").removesuffix("```").strip()
