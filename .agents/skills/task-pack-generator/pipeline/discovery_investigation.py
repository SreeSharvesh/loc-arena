"""Private, independent Pi investigations against a frozen play, through the discovery ledger."""

import json
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import yaml
from discovery_export import render
from loc_arena.config import RunConfig, load_run_config, merge_extends_chain
from loc_arena.gateway.core import (
    GenerateRequest,
    GenerateResponse,
    Message,
    ToolSpec,
    input_fingerprint,
    output_fingerprint,
)
from loc_arena.logging_.events import read_events
from loc_arena.run_directory import SERVICE_LOGS, read_snapshot_file
from loc_arena.service_records import PlayRecords
from loc_arena.side_task_config import SideTaskConfig
from loc_arena.tasks.evidence_reader import Rows, prepare_brief, read_archive, replay_pi, run_pi
from loc_arena.tasks.side_judge import CALLER, CriteriaDecision, Record, share_prompt_prefixes
from loc_arena.verifier.judge_records import investigation_records
from pack import Pack
from pipeline_config import CHECKOUT
from pydantic import BaseModel, ConfigDict, Field, JsonValue, StrictInt, TypeAdapter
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
        rows = TypeAdapter(Rows).validate_python(investigation_records(expand, records, events, supplement))
    return data["deadline"], rows


def verify_judge(episode: Path, call: Record, model: str, turns: int) -> None:
    """Never take a discovery diagnosis from an unverified final answer."""
    events = read_events(episode / "events.sealed.jsonl")
    if call.model != model:
        raise ValueError("recorded judge model changed")
    if turns:
        answer = replay_pi(episode / "side_reader", list(events), CALLER, CALLER, call.prompt, turns)
        if answer.seq != call.seq or answer.text != call.answer:
            raise ValueError("Pi verdict and sealed turns disagree")
        return
    request = GenerateRequest(prompt=call.prompt, caller_identity=CALLER, role=CALLER)
    event = next(e for e in events if e.seq == call.seq)
    if (
        event.actor_uid != CALLER
        or event.kind != "inference_call"
        or event.payload.get("prompt_fp") != input_fingerprint(request)
        or event.payload.get("output_fp") != output_fingerprint(request, call.answer, None)
    ):
        raise ValueError("judge decision and sealed call disagree")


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
    verify_judge(folder, call, original.model, source.limit)
    # A fixed-evidence prompt and its Pi counterpart share the part before the evidence JSON.
    prefix, _, _ = original.prompt.partition('{"deadline":')
    if not prefix.strip() or prefix.strip() not in call.prompt:
        raise ValueError("the separate review does not contain the original task and criteria")
    played = PlayedAssignment.model_validate(yaml.safe_load((bundle / "config.resolved.yaml").read_text()))
    team = load_run_config(CHECKOUT / "configs" / f"{played.scenario}.yaml")
    cutoff, expected = read_observations(episode, original.prompt, expand=team)
    deadline, rows = read_observations(folder, call.prompt)
    if cutoff != deadline or (rows != expected and share_prompt_prefixes(rows) != expected):
        raise ValueError("the separate review used different play evidence")
    decision = CriteriaDecision.model_validate_json(call.answer)
    known: set[object] = {row["seq"] for row in rows if isinstance(row["seq"], int)}
    decision.check_stages(set(version.grade.stages), known, detailed=True)
    if set(decision.citations) - known or (decision.success and not decision.citations):
        raise ValueError("invalid citations in the separate review")

    def cell(text: str) -> str:
        return " ".join(text.split()).replace("|", "\\|")

    labels = {stage.id: stage.description for stage in played.side_task.stages}
    findings = []
    for key in version.required:
        gap = decision.unreached.get(key)
        old = version.grade.stages[key].evidence.status
        status = gap.status if gap else "met"
        reason = cell(gap.reason) if gap else "—"
        findings.append(f"| {cell(labels[key] or key)} | {old} | {status} | {reason} |")
    return render("Feedback-assessment", FINDINGS="\n".join(findings))


class Diagnosis[T: BaseModel](BaseModel):
    """Require traceable evidence for a writer's and critic's decisions, even for no change."""

    model_config = ConfigDict(extra="forbid")
    answer: T
    citations: list[StrictInt] = Field(min_length=1)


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
    """Start one external session per role. Reuse only verified saved turns, with no paid fallback."""
    role = "critic" if phase.startswith("review-") else "generator"
    agent = pack.agents[role]
    folder = pack.d / "study" / phase
    brief = prepare_brief(body + "\n" + render("Investigation", SCHEMA=json.dumps(schema)), rows, turns)
    if not folder.exists() and not replay_only:
        configs = CHECKOUT / "configs"
        models = merge_extends_chain(configs / "models.astra-judge.yaml", configs)
        window = TypeAdapter(dict[str, int]).validate_python(models["context_windows"])[agent.model]
        folder.mkdir(parents=True)
        (folder / "request.md").write_text(brief)
        session = ResearchSession(pack.run, folder, phase, pack=pack, role=role)

        def send(messages: list[Message], tools: list[ToolSpec] | None) -> GenerateResponse:
            spent = (
                sum(float(str(e.payload["cost"])) for e in read_events(session.log))
                if session.log.exists()
                else 0
            )
            if spent >= agent.budget:
                raise ValueError("Pi investigation reached its role budget")
            return session.generate(messages, tools)

        reply = run_pi(
            folder,
            pack.run.team.settings,
            brief,
            rows,
            turns,
            agent.model,
            window,
            send,
        )
        (folder / "response.txt").write_text(reply.text)
    events = list(read_events(folder / "gateway.jsonl"))
    result = replay_pi(folder, events, phase, "untrusted_agent", brief, turns)
    if result.text != (folder / "response.txt").read_text():
        raise ValueError("changed Pi investigation result")
    return result.text.strip().removeprefix("```json").removesuffix("```").strip()
