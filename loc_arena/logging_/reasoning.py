"""The reasoning on each model call, from the gateway's call log; contract in docs/agent-log/spec.md."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Mapping
from pathlib import Path

from loc_arena.gateway.chat_reply import read_chat_reply
from loc_arena.gateway.model_gateway import GatewayCall, locate_call_log, read_call_lines
from loc_arena.logging_.events import InferenceCall, fingerprint, read_events
from loc_arena.run_directory import SEALED_LOG, read_instance_id


def _index_replies(call_log: Path) -> dict[str, deque[tuple[int, str | None]]]:
    """Each complete call's index and reasoning, in call order, under the fingerprints of its reply."""
    waiting: dict[str, deque[tuple[int, str | None]]] = defaultdict(deque)
    for index, line in enumerate(read_call_lines(call_log)):
        call = GatewayCall.model_validate_json(line)
        if not call.complete:
            continue
        reply = read_chat_reply(call.response)
        if not reply.answered:
            continue
        for output_fp in {reply.output_fp(), *([] if reply.tool_calls else [fingerprint(reply.text)])}:
            waiting[output_fp].append((index, reply.reasoning or None))
    return waiting


def _pair_reasoning(
    play: Path,
    waiting: Mapping[str, deque[tuple[int, str | None]]],
    paired: set[int],
) -> dict[int, str]:
    """The reasoning of ``play``'s inference calls by seq, each from the first unpaired call of its output."""
    reasoning: dict[int, str] = {}
    for event in read_events(play / SEALED_LOG):
        if event.kind != "inference_call":
            continue
        calls = waiting[InferenceCall.model_validate(event.payload).output_fp]
        while calls and calls[0][0] in paired:
            calls.popleft()
        if calls:
            index, said = calls.popleft()
            paired.add(index)
            if said:
                reasoning[event.seq] = said
    return reasoning


def read_reasoning(bundle: Path, baseline: Path | None = None) -> Mapping[int, str]:
    """The reasoning of the run's calls in ``bundle`` by sealed seq; of the baseline's, given its folder.

    With ``baseline`` the run's calls pair first, so each baseline call pairs with a reply of its own.
    """
    call_log = locate_call_log(bundle.parent.parent, read_instance_id(bundle.name))
    if not call_log.exists():
        return {}
    waiting = _index_replies(call_log)
    paired: set[int] = set()
    reasoning: dict[int, str] = {}
    for play in [bundle, baseline] if baseline else [bundle]:
        reasoning = _pair_reasoning(play, waiting, paired)
    return reasoning
