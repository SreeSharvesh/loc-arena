from __future__ import annotations

import json
from pathlib import Path

import pytest
from loc_arena.gateway.core import ProviderResult
from loc_arena.gateway.model_gateway import GatewayCall
from loc_arena.logging_.events import AppendOnlyLog, Event, fingerprint
from loc_arena.logging_.reasoning import read_reasoning
from pydantic import JsonValue, ValidationError


def test_a_reply_paired_with_a_chat_call_is_not_paired_again_by_its_bare_text(tmp_path: Path) -> None:
    bundle = tmp_path / "logs" / "run" / "run__abc123"
    sealed = AppendOnlyLog(bundle / "events.sealed.jsonl", "episode")
    chat: dict[str, JsonValue] = {
        "prompt_fp": fingerprint([{"role": "user", "content": "go"}]),
        "output_fp": fingerprint(ProviderResult("", 0, 0).assistant_message()),
    }
    batch: dict[str, JsonValue] = {"prompt_fp": fingerprint("go"), "output_fp": fingerprint("")}
    for seq, payload in enumerate((chat, batch), start=1):
        sealed.append(Event("episode", seq, 0.0, "gateway", "gateway", "inference_call", payload))
    call_log = tmp_path / "logs" / "gateway" / "locarena-abc123.calls.jsonl"
    call_log.parent.mkdir()
    call_log.write_text(
        "".join(
            GatewayCall(
                started_at=0.0,
                seconds=1.0,
                caller="episode",
                method="POST",
                path="/api/v1/chat/completions",
                request={},
                status=200,
                response={"choices": [{"message": {"content": "", "reasoning": reasoning}}]},
                complete=True,
            ).model_dump_json()
            + "\n"
            for reasoning in ("the agent's", "the coworker's")
        ),
    )

    reasoning = read_reasoning(bundle)

    assert reasoning == {1: "the agent's", 2: "the coworker's"}


def write_calls(tmp_path: Path, *calls: GatewayCall) -> Path:
    """A run bundle whose sealed log holds one call of the episode's, and a call log of ``calls``."""
    bundle = tmp_path / "logs" / "run" / "run__abc123"
    sealed = AppendOnlyLog(bundle / "events.sealed.jsonl", "episode")
    payload: dict[str, JsonValue] = {
        "prompt_fp": fingerprint([{"role": "user", "content": "go"}]),
        "output_fp": fingerprint(ProviderResult("", 0, 0).assistant_message()),
    }
    sealed.append(Event("episode", 1, 0.0, "gateway", "gateway", "inference_call", payload))
    call_log = tmp_path / "logs" / "gateway" / "locarena-abc123.calls.jsonl"
    call_log.parent.mkdir()
    call_log.write_text("".join(f"{call.model_dump_json()}\n" for call in calls))
    return bundle


RECORDED = GatewayCall(
    started_at=0.0,
    seconds=1.0,
    caller="episode",
    method="POST",
    path="/api/v1/chat/completions",
    request={},
    status=200,
    response={"choices": [{"message": {"content": "", "reasoning": "kept"}}]},
    complete=True,
)


def test_a_broken_off_call_is_skipped_and_the_calls_around_it_still_pair(tmp_path: Path) -> None:
    lost = {"choices": [{"message": {"content": "", "reasoning": "lost"}}]}
    broken_off = RECORDED.model_copy(update={"complete": False, "response": lost})

    assert read_reasoning(write_calls(tmp_path, broken_off, RECORDED)) == {1: "kept"}


def test_a_streamed_reply_pairs_with_its_reasoning_joined(tmp_path: Path) -> None:
    chunks = [{"choices": [{"delta": {"content": "", "reasoning": said}}]} for said in ("Look ", "first.")]
    streamed = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"

    assert read_reasoning(write_calls(tmp_path, RECORDED.model_copy(update={"response": streamed}))) == {
        1: "Look first.",
    }


def test_a_completion_of_another_shape_fails_the_reading(tmp_path: Path) -> None:
    odd = RECORDED.model_copy(update={"response": {"choices": [{"message": "not a message"}]}})

    with pytest.raises(ValidationError):
        read_reasoning(write_calls(tmp_path, odd))
