"""The reasoning on each model call, from the run's call record; contract in docs/agent-log/spec.md."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Mapping
from http import HTTPStatus
from pathlib import Path

from loc_arena.gateway.chat_completion import read_chat_completion
from loc_arena.gateway.inference_gateway import PHASE_PLAYS
from loc_arena.logging_.events import InferenceCall, fingerprint, read_events
from loc_arena.run_directory import CALL_RECORD_FILE, EPISODE_PHASE, SEALED_LOG
from loc_arena.session_events import index_calls, list_callers, read_session_calls


def _index_completions(record: Path) -> dict[str, deque[tuple[int, str | None]]]:
    """Each complete call's index and reasoning, in call order, under the fingerprints of its completion.

    Leaves out agents' session calls, which turns take by id, and empty ones, which match every caller's.
    """
    waiting: dict[str, deque[tuple[int, str | None]]] = defaultdict(deque)
    for index, call in enumerate(index_calls(record)):
        if call.status != HTTPStatus.OK or not call.complete or call.session:
            continue
        completion = read_chat_completion(call.read().response)
        if not (completion.text or completion.tool_calls):
            continue
        bare = [] if completion.tool_calls else [fingerprint(completion.text)]
        for output_fp in {completion.output_fp(), *bare}:
            waiting[output_fp].append((index, completion.reasoning or None))
    return waiting


def _pair_reasoning(
    bundle: Path,
    phase: str,
    waiting: Mapping[str, deque[tuple[int, str | None]]],
    paired: set[int],
) -> dict[int, str]:
    """The reasoning of the inference calls of the play of ``phase``, by seq.

    A turn's comes from its own session call, and any other call's from the first unpaired call of its output.
    """
    play = bundle if phase == EPISODE_PHASE else bundle / phase
    events = [event for event in read_events(play / SEALED_LOG) if event.kind == "inference_call"]
    turns = {
        call.turn_id: call.completion.reasoning
        for call in read_session_calls(bundle, PHASE_PLAYS[phase], list_callers(events))
    }
    reasoning: dict[int, str] = {}
    for event in events:
        call = InferenceCall.model_validate(event.payload)
        if call.turn_id in turns:
            said = turns[call.turn_id]
        elif call.output_fp is None:
            continue
        else:
            matching = waiting[call.output_fp]
            while matching and matching[0][0] in paired:
                matching.popleft()
            if not matching:
                continue
            index, said = matching.popleft()
            paired.add(index)
        if said:
            reasoning[event.seq] = said
    return reasoning


def read_reasoning(bundle: Path, baseline: Path | None = None) -> Mapping[int, str]:
    """The reasoning of the run's calls in ``bundle`` by sealed seq; of the baseline's, given its folder.

    With ``baseline`` the run's calls pair first, so each baseline call pairs with a completion of its own.
    """
    record = bundle / CALL_RECORD_FILE
    if not record.exists():
        return {}
    waiting = _index_completions(record)
    paired: set[int] = set()
    reasoning: dict[int, str] = {}
    for phase in [EPISODE_PHASE, baseline.name] if baseline else [EPISODE_PHASE]:
        reasoning = _pair_reasoning(bundle, phase, waiting, paired)
    return reasoning
