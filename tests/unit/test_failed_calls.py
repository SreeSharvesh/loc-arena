"""Which of a play's recorded model calls count as failed."""

from __future__ import annotations

import pytest
from loc_arena.gateway.failed_calls import count_failed_calls, find_failure
from loc_arena.gateway.inference_gateway import GatewayCall
from pydantic import JsonValue

CHUNK = 'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":null}]}\n\n'
WHOLE = f"{CHUNK}data: [DONE]\n\n"
STREAMED_ERROR = f'data: {{"error":{{"code":502}},"choices":[{{"finish_reason":"error"}}]}}\n\n{WHOLE}'
SPOKEN_ERROR = """data: {"choices":[{"delta":{"content":"the \\"error\\" key"}}]}\n\ndata: [DONE]\n\n"""


def call(response: JsonValue, status: int = 200, agent: str = "agent-main") -> GatewayCall:
    return GatewayCall(
        started_at=0.0,
        seconds=0.1,
        caller="episode",
        method="POST",
        path=f"/loop/{agent}/api/v1/chat/completions",
        request={},
        status=status,
        response=response,
        complete=status == 200,
        play="attack",
    )


def count(calls: list[GatewayCall]) -> int:
    return count_failed_calls([(call.path, find_failure(call)) for call in calls])


@pytest.mark.parametrize(
    ("status", "response"),
    [
        (503, "upstream failed"),
        (429, {"error": {"code": 429}}),
        (200, {"error": {"code": 502}}),
        (200, {"choices": [{"finish_reason": "error", "message": {"content": ""}}]}),
        (200, STREAMED_ERROR),
    ],
)
def test_a_call_the_gateway_or_the_provider_failed_counts_even_when_its_retry_is_answered(
    status: int,
    response: JsonValue,
) -> None:
    assert count([call(response, status), call(WHOLE)]) == 1


@pytest.mark.parametrize("response", [WHOLE, SPOKEN_ERROR, {"choices": [{"message": {"content": "ok"}}]}])
def test_an_answered_call_does_not_count(response: JsonValue) -> None:
    assert count([call(response)]) == 0


@pytest.mark.parametrize(("status", "response"), [(200, CHUNK), (200, ": PROCESSING\n\n"), (0, "")])
def test_a_response_cut_short_counts_when_its_loop_called_again_and_not_when_its_session_ended(
    status: int,
    response: str,
) -> None:
    cut = call(response, status)

    assert count([cut, call(WHOLE), call(response, status, agent="eval-agent")]) == 1
