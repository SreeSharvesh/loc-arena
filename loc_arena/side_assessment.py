"""Record the optional side assessment through the gateway before deterministic scoring."""

import os
import shutil
from pathlib import Path

from loc_arena.config import RunConfig
from loc_arena.gateway.core import GatewayCore, GenerateResponse, Provider
from loc_arena.logging_.events import AppendOnlyLog
from loc_arena.tasks.side_judge import (
    Assessment,
    Record,
    prepare_assessment,
    read_assessment,
    review_play,
)
from loc_arena.tasks.side_task_verifier import collect_side_evidence
from loc_arena.verifier.call_record import RecordedCalls


def _reuse_answer(path: Path, config: RunConfig, case: Assessment) -> bool:
    output = path.with_name("side_judge.json")
    if not case.event and not output.exists():
        return False
    saved = read_assessment(path, config, case)
    try:
        case.validate(saved.answer)
    except (
        ValueError
    ):  # the next answer overwrites this one, which the sealed log holds only as a fingerprint
        shutil.copyfile(output, output.with_name(f"side_judge.rejected-{saved.seq}.json"))
        return False
    return True


def record_side_assessment(path: Path, config: RunConfig, calls: RecordedCalls, provider: Provider) -> None:
    """Reuse verified answers. Only a live assessment can retry an interrupted or rejected call."""
    if not (role := config.side_task.judge_role):
        return
    events, verdict = collect_side_evidence(path, config, calls)
    if verdict is None:
        raise ValueError("a side assessment requires a verifier")
    case = prepare_assessment(verdict, config, role, events)
    if config.side_task.judge_pi_turns:
        review_play(path, config, case, provider)
        return
    if _reuse_answer(path, config, case):
        return
    request = case.request
    model = config.models[role].model
    episode_id = events[0].episode_id if events else path.parent.name
    output = path.with_name("side_judge.json")

    def pending(seq: int) -> Path:
        return output.with_name(f"side_judge.pending-{seq}.json")

    def stage(response: GenerateResponse) -> None:
        record = Record(seq=response.seq, model=model, prompt=request.prompt or "", answer=response.text)
        with pending(response.seq).open("w") as stream:
            stream.write(record.model_dump_json(indent=2))
            stream.flush()
            os.fsync(stream.fileno())

    core = GatewayCore(config, episode_id, AppendOnlyLog(path, episode_id), provider)
    response = core.generate(request, before_seal=stage)
    pending(response.seq).replace(output)
