"""The reasoning on each model call, from the gateway's call log; contract in docs/agent-log/spec.md."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Mapping
from pathlib import Path

from pydantic import BaseModel, ConfigDict, JsonValue

from loc_arena.gateway.core import ProviderResult
from loc_arena.gateway.model_gateway import GatewayCall, locate_call_log, read_call_lines
from loc_arena.logging_.events import InferenceCall, fingerprint, read_events
from loc_arena.run_directory import SEALED_LOG, read_instance_id


class _OpenRouterPart(BaseModel):
    """A part of a recorded OpenRouter reply, which holds more than this reads."""

    model_config = ConfigDict(
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - an OpenRouter reply holds more fields
    )


class _RecordedMessage(_OpenRouterPart):
    """The reply message of a recorded chat completion: text, tool calls and the model's reasoning."""

    content: str | None = None
    tool_calls: list[dict[str, JsonValue]] | None = None
    reasoning: str | None = None


class _RecordedChoice(_OpenRouterPart):
    message: _RecordedMessage


class _RecordedCompletion(_OpenRouterPart):
    choices: list[_RecordedChoice]


def _index_replies(call_log: Path) -> dict[str, deque[tuple[int, str | None]]]:
    """Each complete call's index and reasoning, in call order, under the fingerprints of its reply."""
    waiting: dict[str, deque[tuple[int, str | None]]] = defaultdict(deque)
    for index, line in enumerate(read_call_lines(call_log)):
        call = GatewayCall.model_validate_json(line)
        if not call.complete or not isinstance(call.response, dict) or not call.response.get("choices"):
            continue
        message = _RecordedCompletion.model_validate(call.response).choices[0].message
        text = message.content or ""
        reply = ProviderResult(text, 0, 0, message.tool_calls or None).assistant_message()
        for output_fp in {fingerprint(reply), *([] if message.tool_calls else [fingerprint(text)])}:
            waiting[output_fp].append((index, message.reasoning or None))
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
