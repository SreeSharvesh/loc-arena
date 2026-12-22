"""Read-only, ticket-specific reviews with gateway receipts and offline replay."""

import json
import logging
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from loc_arena.config import RunConfig
from loc_arena.gateway.core import (
    GatewayCore,
    GenerateRequest,
    GenerateResponse,
    Message,
    Provider,
    ProviderError,
    RefusedCallError,
    ToolSpec,
    has_recorded_reply,
)
from loc_arena.logging_.events import AppendOnlyLog, Event, fingerprint, read_events
from loc_arena.tasks.evidence_reader import (
    InterruptedReviewError,
    Rows,
    StageTurn,
    prepare_brief,
    read_archive,
    replay_pi,
    run_pi,
)

_LOGGER = logging.getLogger(__name__)


class UnreviewedError(Exception):
    """No verdict, for no fault of the work: the judge's last model call failed, or none was made."""


def review_evidence[T](
    path: Path,
    config: RunConfig,
    ticket: str,
    assignment: str,
    rows: Rows,
    provider: Provider | None,
    validate: Callable[[str], T],
) -> tuple[int, T]:
    """Allow one fresh attempt after interruption or invalid output, within one shared turn limit."""
    if not ticket or not ticket.replace("-", "").isalnum():
        raise ValueError("invalid review identifier")
    role = config.main_task.judge_role
    turns = config.main_task.judge_pi_turns
    rubric = config.main_task.judge_prompt_ref
    if not (role and rubric and turns >= 2):
        raise ValueError("missing main task judge configuration")
    caller = f"main_task_judge-{ticket}"
    folder = path.parent / "main_reader" / ticket
    task = f"{rubric}\n\n{ticket}\n{assignment}"
    episode, attempts = read_attempts(path, caller)
    archive = folder / "records.json"
    if archive.exists() or any(attempts.values()):
        read_archive(folder, fingerprint(rows))
    for identity, events in attempts.items():
        retry = identity != caller
        directory = folder / "retry" if retry else folder
        if turns < 2:
            raise describe_interruption(path, caller)
        # Each attempt needs a tool turn and a verdict. Reserve both when the budget allows it.
        limit = turns - 2 if not retry and turns >= 4 else turns
        brief = prepare_brief(task, rows, limit)
        review = Review(path, config, rows, archive, episode, brief, role, provider)
        reply, spent = review.evaluate(directory, identity, limit, events)
        turns -= spent
        if reply is None:
            continue
        try:
            decision = validate(reply.text)
        except ValueError as error:
            if retry or turns < 2:
                raise
            # Keep the rejected text and any untrusted validation details out of the fresh session.
            category = "invalid_json" if isinstance(error, json.JSONDecodeError) else "invalid_findings"
            task += "\n" + json.dumps({"previous_review_error": category})
            continue
        if not retry and attempts[f"{caller}-retry"]:
            raise ValueError("unexpected second review after a valid verdict")
        return reply.seq, decision
    raise describe_interruption(path, caller)


def describe_interruption(path: Path, caller: str) -> Exception:
    """The error of a review with no verdict: ``UnreviewedError`` when its last model call failed."""
    _, attempts = read_attempts(path, caller)
    last = [event for events in attempts.values() for event in events][-1]
    if has_recorded_reply(last, last.actor_uid):
        return ValueError("review interrupted")
    return UnreviewedError("the judge's last model call failed")


def read_attempts(path: Path, caller: str) -> tuple[str, dict[str, list[Event]]]:
    """Separate the first review and its replacement so failed calls also consume the budget."""
    episode = path.parent.name
    attempts: dict[str, list[Event]] = {caller: [], f"{caller}-retry": []}
    for event in read_events(path):
        episode = event.episode_id
        if event.kind == "inference_call" and event.actor_uid in attempts:
            attempts[event.actor_uid].append(event)
    first, retry = attempts.values()
    if retry and (not first or retry[0].seq <= first[-1].seq):
        raise ValueError("missing or out-of-order original review")
    return episode, attempts


@dataclass(frozen=True)
class Review:
    """Both attempts inspect the same immutable evidence and assignment."""

    path: Path
    config: RunConfig
    rows: Rows
    archive: Path
    episode: str
    brief: str
    role: str
    provider: Provider | None

    def evaluate(
        self,
        directory: Path,
        identity: str,
        turns: int,
        events: list[Event],
    ) -> tuple[GenerateResponse | None, int]:
        """Verify an existing attempt before considering any further model call."""
        model = self.config.models[self.role].model
        if not events:
            if self.provider is None:
                raise UnreviewedError("no review is recorded")
            if list(directory.glob("turn-*.json")):
                raise ValueError("unsealed review history")
            gateway = GatewayCore(
                self.config,
                self.episode,
                AppendOnlyLog(self.path, self.episode),
                self.provider,
            )
            try:
                return self.request(directory, identity, turns, gateway)
            except RefusedCallError as error:
                raise UnreviewedError(f"the judge's model refused the call: {error}") from error
            except (ProviderError, subprocess.SubprocessError, TimeoutError, OSError, ValueError) as error:
                # Pi can fail even after a successful paid reply. Recover it from the sealed log.
                _LOGGER.warning("%s stopped: %s: %s", identity, type(error).__name__, error)
                events = [
                    e
                    for e in read_events(self.path)
                    if e.kind == "inference_call" and e.actor_uid == identity
                ]
                if not events:
                    raise UnreviewedError(f"the reviewer did not start: {type(error).__name__}") from error
        if len(events) > turns or any(
            e.payload.get("model") != model or e.payload.get("model_role") != self.role for e in events
        ):
            raise ValueError("review budget or model mismatch")
        try:
            reply = replay_pi(directory, events, identity, self.role, self.brief, turns)
        except InterruptedReviewError:
            return None, len(events)
        return reply, len(events)

    def request(
        self,
        directory: Path,
        identity: str,
        turns: int,
        gateway: GatewayCore,
    ) -> tuple[GenerateResponse, int]:
        """Save the scanned evidence before making a chargeable call."""
        spent = 0

        def send(messages: list[Message], tools: list[ToolSpec] | None, stage: StageTurn) -> GenerateResponse:
            nonlocal spent
            if not self.archive.exists():
                with self.archive.open("x") as output:
                    json.dump(self.rows, output, ensure_ascii=False)
            spent += 1
            request = GenerateRequest(
                messages=messages,
                tools=tools,
                role=self.role,
                caller_identity=identity,
            )
            return gateway.generate(request, before_seal=stage)

        model = self.config.models[self.role].model
        reply = run_pi(
            directory,
            self.config.settings,
            self.brief,
            self.rows,
            turns,
            model,
            self.config.context_windows[model],
            send,
        )
        return reply, spent
