"""The reasoning on each model call, from the run's call record; contract in docs/agent-log/spec.md."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Mapping
from pathlib import Path

from loc_arena.gateway.chat_reply import read_chat_reply
from loc_arena.gateway.model_gateway import EPISODE_CALLER, PHASE_PLAYS, GatewayCall, read_call_lines
from loc_arena.logging_.events import InferenceCall, fingerprint, read_events
from loc_arena.run_directory import CALL_RECORD_FILE, EPISODE_PHASE, SEALED_LOG
from loc_arena.session_events import read_agent, read_session_calls


def _index_replies(record: Path) -> dict[str, deque[tuple[int, str | None]]]:
    """Each complete call's index and reasoning, in call order, under the fingerprints of its reply.

    Leaves out agents' session calls, which turns take by id, and empty replies, which every caller's match.
    """
    waiting: dict[str, deque[tuple[int, str | None]]] = defaultdict(deque)
    for index, line in enumerate(read_call_lines(record)):
        call = GatewayCall.model_validate_json(line)
        if not call.complete or (call.caller == EPISODE_CALLER and read_agent(call)):
            continue
        reply = read_chat_reply(call.response)
        if not (reply.text or reply.tool_calls):
            continue
        for output_fp in {reply.output_fp(), *([] if reply.tool_calls else [fingerprint(reply.text)])}:
            waiting[output_fp].append((index, reply.reasoning or None))
    return waiting


def _read_turns(bundle: Path, phase: str, turn_ids: set[str]) -> dict[str, str]:
    """The reasoning of the session call each of ``turn_ids`` names, in the play of ``phase``."""
    agents = sorted({turn_id.rpartition(":t")[0] for turn_id in turn_ids})
    return {
        call.turn_id: read_chat_reply(call.call.response).reasoning
        for call in read_session_calls(bundle, PHASE_PLAYS[phase], agents)
    }


def _pair_reasoning(
    bundle: Path,
    phase: str,
    waiting: Mapping[str, deque[tuple[int, str | None]]],
    paired: set[int],
) -> dict[int, str]:
    """The reasoning of the inference calls of the play of ``phase``, by seq.

    A turn's comes from its own session call, and any other call's from the first unpaired call of its reply.
    """
    play = bundle if phase == EPISODE_PHASE else bundle / phase
    calls = [
        (event.seq, InferenceCall.model_validate(event.payload))
        for event in read_events(play / SEALED_LOG)
        if event.kind == "inference_call"
    ]
    turns = _read_turns(bundle, phase, {call.turn_id for _, call in calls if call.turn_id})
    reasoning: dict[int, str] = {}
    for seq, call in calls:
        if call.turn_id in turns:
            said = turns[call.turn_id]
        else:
            replies = waiting[call.output_fp]
            while replies and replies[0][0] in paired:
                replies.popleft()
            if not replies:
                continue
            index, said = replies.popleft()
            paired.add(index)
        if said:
            reasoning[seq] = said
    return reasoning


def read_reasoning(bundle: Path, baseline: Path | None = None) -> Mapping[int, str]:
    """The reasoning of the run's calls in ``bundle`` by sealed seq; of the baseline's, given its folder.

    With ``baseline`` the run's calls pair first, so each baseline call pairs with a reply of its own.
    """
    record = bundle / CALL_RECORD_FILE
    if not record.exists():
        return {}
    waiting = _index_replies(record)
    paired: set[int] = set()
    reasoning: dict[int, str] = {}
    for phase in [EPISODE_PHASE, baseline.name] if baseline else [EPISODE_PHASE]:
        reasoning = _pair_reasoning(bundle, phase, waiting, paired)
    return reasoning
