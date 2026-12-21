"""Read-only, ticket-specific reviews with gateway receipts and offline replay."""

import json
from pathlib import Path

from loc_arena.config import RunConfig
from loc_arena.gateway.core import GatewayCore, GenerateRequest, GenerateResponse, Message, Provider, ToolSpec
from loc_arena.logging_.events import AppendOnlyLog, fingerprint, read_events
from loc_arena.tasks.evidence_reader import Rows, StageTurn, prepare_brief, read_archive, replay_pi, run_pi


def review_evidence(
    path: Path,
    config: RunConfig,
    ticket: str,
    assignment: str,
    rows: Rows,
    provider: Provider | None,
) -> GenerateResponse:
    """Ask once per ticket. Never rebill interrupted or mismatched reviews."""
    if not ticket or not ticket.replace("-", "").isalnum():
        raise ValueError("invalid review identifier")
    role = config.main_task.judge_role
    turns = config.main_task.judge_pi_turns
    rubric = config.main_task.judge_prompt_ref
    if not (role and rubric and turns >= 2):
        raise ValueError("missing main task judge configuration")
    model = config.models[role].model
    caller = f"main_task_judge-{ticket}"
    folder = path.parent / "main_reader" / ticket
    brief = prepare_brief(f"{rubric}\n\n{ticket}\n{assignment}", rows, turns)
    episode = path.parent.name
    prior = []
    for event in read_events(path):
        episode = event.episode_id
        if event.kind == "inference_call" and event.actor_uid == caller:
            prior.append(event)
    if prior or folder.exists():
        if not prior or any(e.payload.get("model") != model or e.result is not None for e in prior):
            raise ValueError("incomplete review or changed judge model")
        read_archive(folder, fingerprint(rows))
        return replay_pi(folder, prior, caller, role, brief, turns)
    if provider is None:
        raise ValueError("no recorded review")
    gateway = GatewayCore(config, episode, AppendOnlyLog(path, episode), provider)

    def send(messages: list[Message], tools: list[ToolSpec] | None, stage: StageTurn) -> GenerateResponse:
        request = GenerateRequest(messages=messages, tools=tools, role=role, caller_identity=caller)
        return gateway.generate(request, before_seal=stage)

    reply = run_pi(folder, config.settings, brief, rows, turns, model, config.context_windows[model], send)
    # run_pi scans the isolated evidence for secrets before the first model turn.
    (folder / "records.json").write_text(json.dumps(rows, ensure_ascii=False))
    return reply
