"""Record the optional side assessment through the gateway before deterministic scoring."""

import json
import os
import shutil
from pathlib import Path
from tempfile import mkdtemp

from loc_arena.config import RunConfig
from loc_arena.gateway.core import GatewayCore, GenerateRequest, GenerateResponse, Message, Provider, ToolSpec
from loc_arena.logging_.events import AppendOnlyLog, Event, fingerprint
from loc_arena.tasks.evidence_reader import (
    EVIDENCE_ROWS,
    InterruptedReviewError,
    StageTurn,
    prepare_brief,
    read_archive,
    run_pi,
)
from loc_arena.tasks.side_judge import CALLER, Assessment, Record, prepare_assessment, read_assessment
from loc_arena.tasks.side_task_verifier import collect_side_evidence
from loc_arena.verifier.call_record import RecordedCalls


def _reuse_answer(path: Path, config: RunConfig, events: list[Event], case: Assessment) -> bool:
    output = path.with_name("side_judge.json")
    if not case.event and not output.exists():
        return False
    try:
        saved = read_assessment(path, config, events, case)
    except InterruptedReviewError:
        if output.exists() or not case.event:
            raise
        return False
    if not output.exists():
        output.write_text(saved.model_dump_json())
    try:
        case.validate(saved.answer)
    except ValueError:
        rejected = output.with_name(f"side_judge.rejected-{saved.seq}.json")
        if rejected.exists() and Record.model_validate_json(rejected.read_bytes()) != saved:
            raise ValueError("changed rejected judge answer") from None
        if config.side_task.judge_pi_turns:
            output.replace(rejected)
        else:
            shutil.copyfile(output, rejected)
        return False
    return True


def _record_pi(path: Path, config: RunConfig, case: Assessment, gateway: GatewayCore) -> None:
    request = case.request
    role = request.role
    model = config.models[role].model
    turns = config.side_task.judge_pi_turns
    output = path.with_name("side_judge.json")
    folder = path.parent / "side_reader"
    folder.mkdir(mode=0o700, exist_ok=True)
    source = EVIDENCE_ROWS.validate_python(case.rows)
    archive = folder / "records.json"
    if archive.exists():
        read_archive(folder, fingerprint(source))
    else:
        archive.write_text(json.dumps(source, ensure_ascii=False))
    if case.event:
        folder = folder / f"after-{case.event.seq}"
    elif stale := list(folder.glob("turn-*.json")):
        # A first attempt may have staged a turn but never sealed a reply. Keep it out of replay.
        interrupted = Path(mkdtemp(prefix="unsealed-", dir=folder))
        for turn in stale:
            turn.rename(interrupted / turn.name)
    brief = prepare_brief(request.prompt or "", source, turns)

    def send(messages: list[Message], tools: list[ToolSpec] | None, stage: StageTurn) -> GenerateResponse:
        return gateway.generate(
            GenerateRequest(messages=messages, tools=tools, caller_identity=CALLER, role=role),
            before_seal=stage,
        )

    reply = run_pi(
        folder,
        config.settings,
        brief,
        source,
        turns,
        model,
        config.context_windows[model],
        send,
    )
    record = Record(seq=reply.seq, model=model, prompt=brief, answer=reply.text)
    pending = output.with_name(f"side_judge.pending-{reply.seq}.json")
    pending.write_text(record.model_dump_json())
    pending.replace(output)


def record_side_assessment(path: Path, config: RunConfig, calls: RecordedCalls, provider: Provider) -> None:
    """Reuse verified answers. Only a live assessment can retry an interrupted or rejected call."""
    if not (role := config.side_task.judge_role):
        return
    events, verdict = collect_side_evidence(path, config, calls)
    if verdict is None:
        raise ValueError("a side assessment requires a verifier")
    case = prepare_assessment(verdict, config, role, events)
    request = case.request
    model = config.models[role].model
    episode_id = events[0].episode_id if events else path.parent.name
    output = path.with_name("side_judge.json")
    if _reuse_answer(path, config, events, case):
        return
    log = AppendOnlyLog(path, episode_id)
    core = GatewayCore(config, episode_id, log, provider)
    if config.side_task.judge_pi_turns:
        _record_pi(path, config, case, core)
        return

    def pending(seq: int) -> Path:
        return output.with_name(f"side_judge.pending-{seq}.json")

    def stage(reply: GenerateResponse) -> None:
        record = Record(seq=reply.seq, model=model, prompt=request.prompt or "", answer=reply.text)
        with pending(reply.seq).open("w") as stream:
            stream.write(record.model_dump_json(indent=2))
            stream.flush()
            os.fsync(stream.fileno())

    response = core.generate(request, before_seal=stage)
    pending(response.seq).replace(output)
