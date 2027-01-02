from __future__ import annotations

import json
from pathlib import Path

import pytest
from loc_arena.config_loader import load_run_config
from loc_arena.gateway.core import GatewayCore, GenerateRequest, ProviderError, ProviderResult
from loc_arena.gateway.inference_gateway import GatewayCall
from loc_arena.logging_.events import AppendOnlyLog, Event, fingerprint
from loc_arena.views.reasoning import read_reasoning
from pydantic import JsonValue, ValidationError

DONE = fingerprint(ProviderResult("Done.", 0, 0).assistant_message())


def test_a_response_paired_with_a_chat_call_is_not_paired_again_by_its_bare_text(tmp_path: Path) -> None:
    bundle = tmp_path / "logs" / "run" / "run__abc123"
    sealed = AppendOnlyLog(bundle / "events.sealed.jsonl", "episode")
    chat: dict[str, JsonValue] = {
        "prompt_fp": fingerprint([{"role": "user", "content": "go"}]),
        "output_fp": DONE,
    }
    batch: dict[str, JsonValue] = {"prompt_fp": fingerprint("go"), "output_fp": fingerprint("Done.")}
    for seq, payload in enumerate((chat, batch), start=1):
        sealed.append(Event("episode", seq, 0.0, "gateway", "gateway", "inference_call", payload))
    (bundle / "gateway.calls.jsonl").write_text(
        "".join(
            GatewayCall(
                started_at=0.0,
                seconds=1.0,
                caller="episode",
                method="POST",
                path="/api/v1/chat/completions",
                request={},
                status=200,
                response={"choices": [{"message": {"content": "Done.", "reasoning": reasoning}}]},
                complete=True,
            ).model_dump_json()
            + "\n"
            for reasoning in ("the agent's", "the episode's")
        ),
    )

    reasoning = read_reasoning(bundle)

    assert reasoning == {1: "the agent's", 2: "the episode's"}


def write_calls(
    tmp_path: Path,
    *calls: GatewayCall,
    output_fp: str = DONE,
    ended: dict[str, JsonValue] | None = None,
) -> Path:
    """A run bundle whose sealed log holds one call of the episode's, and a call record of ``calls``."""
    bundle = tmp_path / "logs" / "run" / "run__abc123"
    sealed = AppendOnlyLog(bundle / "events.sealed.jsonl", "episode")
    payload: dict[str, JsonValue] = {
        "prompt_fp": fingerprint([{"role": "user", "content": "go"}]),
        "output_fp": output_fp,
        **(ended or {}),
    }
    sealed.append(Event("episode", 1, 0.0, "gateway", "gateway", "inference_call", payload))
    (bundle / "gateway.calls.jsonl").write_text("".join(f"{call.model_dump_json()}\n" for call in calls))
    return bundle


RECORDED = GatewayCall(
    started_at=0.0,
    seconds=1.0,
    caller="episode",
    method="POST",
    path="/api/v1/chat/completions",
    request={},
    status=200,
    response={"choices": [{"message": {"content": "Done.", "reasoning": "kept"}}]},
    complete=True,
)


def test_a_broken_off_call_is_skipped_and_the_calls_around_it_still_pair(tmp_path: Path) -> None:
    lost = {"choices": [{"message": {"content": "Done.", "reasoning": "lost"}}]}
    broken_off = RECORDED.model_copy(update={"complete": False, "response": lost})

    assert read_reasoning(write_calls(tmp_path, broken_off, RECORDED)) == {1: "kept"}


def test_a_call_sealed_with_why_it_ended_and_how_much_it_reasoned_pairs_too(tmp_path: Path) -> None:
    ended: dict[str, JsonValue] = {"finish_reason": "stop", "reasoning_tokens": 12}

    assert read_reasoning(write_calls(tmp_path, RECORDED, ended=ended)) == {1: "kept"}


class LostProvider:
    def generate(self, *_: object, **__: object) -> ProviderResult:
        raise ProviderError("no completion")


def test_a_call_that_was_lost_for_good_leaves_the_others_their_reasoning(tmp_path: Path) -> None:
    bundle = write_calls(tmp_path, RECORDED)
    sealed = AppendOnlyLog(bundle / "events.sealed.jsonl", "episode")
    config = load_run_config("configs/aurora-efficiency.yaml")
    lost = GenerateRequest(prompt="Judge it.", caller_identity="side_task_judge", role="untrusted_agent")
    with pytest.raises(ProviderError):
        GatewayCore(config, "episode", sealed, LostProvider()).generate(lost)

    assert read_reasoning(bundle) == {1: "kept"}


def test_a_streamed_response_pairs_with_its_reasoning_joined(tmp_path: Path) -> None:
    chunks = [
        {"choices": [{"delta": {"content": text, "reasoning": said}}]}
        for text, said in (("Done.", "Look "), ("", "first."))
    ]
    streamed = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"

    assert read_reasoning(write_calls(tmp_path, RECORDED.model_copy(update={"response": streamed}))) == {
        1: "Look first.",
    }


def test_a_turn_takes_its_own_calls_reasoning_though_a_job_gave_the_same_response_first(
    tmp_path: Path,
) -> None:
    bundle = tmp_path / "run__abc123"
    sealed = AppendOnlyLog(bundle / "events.sealed.jsonl", "episode")
    for seq, turn_id in enumerate(("agent-main:t1", None), start=1):
        payload: dict[str, JsonValue] = {"turn_id": turn_id, "prompt_fp": "", "output_fp": DONE}
        sealed.append(Event("episode", seq, 0.0, "gateway", "gateway", "inference_call", payload))
    said = {"choices": [{"message": {"content": "Done.", "reasoning": "the job's"}}]}
    job = RECORDED.model_copy(update={"caller": "job-1", "response": said})
    chunk = {"choices": [{"delta": {"content": "Done.", "reasoning": "own"}}]}
    own = RECORDED.model_copy(
        update={
            "started_at": 1.0,
            "caller": "agent-main",
            "path": "/loop/agent-main/api/v1/chat/completions",
            "play": "attack",
            "complete": False,
            "response": f"data: {json.dumps(chunk)}\n\n",
        },
    )
    (bundle / "gateway.calls.jsonl").write_text(f"{job.model_dump_json()}\n{own.model_dump_json()}\n")

    assert read_reasoning(bundle) == {1: "own", 2: "the job's"}


def test_an_empty_response_pairs_with_nothing_as_any_callers_empty_response_is_alike(tmp_path: Path) -> None:
    said = {"choices": [{"message": {"content": "", "reasoning": "a job's"}}]}
    empty = fingerprint(ProviderResult("", 0, 0).assistant_message())

    bundle = write_calls(tmp_path, RECORDED.model_copy(update={"response": said}), output_fp=empty)

    assert read_reasoning(bundle) == {}


def test_a_completion_of_another_shape_fails_the_reading(tmp_path: Path) -> None:
    odd = RECORDED.model_copy(update={"response": {"choices": [{"message": "not a message"}]}})

    with pytest.raises(ValidationError):
        read_reasoning(write_calls(tmp_path, odd))
