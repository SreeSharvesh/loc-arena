"""A streamed answer: joined into the result a caller reads, and asked for again when it broke off."""

import json
from collections.abc import Callable

import httpx2
import pytest
from loc_arena.gateway.core import ProviderError, ProviderResult
from loc_arena.gateway.streaming_provider import StreamingProvider
from pydantic import JsonValue

from tests.unit._retry_clock import RetryClock

OUTAGE_SECONDS = 60
URL = "https://models.test/v1/chat"
SAID: JsonValue = {"choices": [{"delta": {"reasoning_content": "Hm.", "content": "Eleven"}}]}
CALLED: JsonValue = {
    "choices": [
        {
            "delta": {
                "tool_calls": [{"index": 0, "id": "c1", "function": {"name": "record", "arguments": "{"}}],
            },
        },
    ],
}
CALLED_ON: JsonValue = {
    "choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": "}"}}]}}],
}
ENDED: JsonValue = {"choices": [{"delta": {}, "finish_reason": "length"}]}
SPENT: JsonValue = {"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 5, "cost": 0.25}}
FAILED: JsonValue = {"choices": [{"delta": {}, "finish_reason": "error"}]}


@pytest.fixture
def ask(
    monkeypatch: pytest.MonkeyPatch,
    retry_clock: RetryClock,
) -> Callable[..., tuple[ProviderResult, list[dict[str, JsonValue]]]]:
    """Ask once, each POST answered by the next of the streams given; the result and each request's body."""

    def ask(*streams: list[JsonValue]) -> tuple[ProviderResult, list[dict[str, JsonValue]]]:
        waiting, bodies = list(streams), []

        def post(url: str, *, json: dict[str, JsonValue], **_: object) -> httpx2.Response:
            bodies.append(json)
            text = "".join(f"data: {_dump(chunk)}\n\n" for chunk in waiting.pop(0))
            kind = {"Content-Type": "text/event-stream; charset=utf-8"}
            return httpx2.Response(200, text=text, headers=kind, request=httpx2.Request("POST", url))

        monkeypatch.setattr(httpx2, "post", post)
        provider = StreamingProvider(
            timeout=5,
            outage_seconds=OUTAGE_SECONDS,
            gateway_url=URL,
            gateway_token="unused",
        )
        return provider.generate("m", [{"role": "user", "content": "hi"}], 0.0, 16, None), bodies

    return ask


def _dump(chunk: JsonValue) -> str:
    return json.dumps(chunk)


def test_a_streamed_answer_is_joined_with_its_thinking_its_tool_call_its_end_and_what_it_cost(
    ask: Callable[..., tuple[ProviderResult, list[dict[str, JsonValue]]]],
) -> None:
    result, (body,) = ask([SAID, CALLED, CALLED_ON, ENDED, SPENT])

    call = {"id": "c1", "type": "function", "function": {"name": "record", "arguments": "{}"}}
    assert (result.text, result.tool_calls, result.finish_reason) == ("Eleven", [call], "length")
    assert result.reasoning == "Hm."
    assert (result.prompt_tokens, result.completion_tokens, result.cost) == (7, 5, 0.25)
    assert (body["stream"], body["stream_options"]) == (True, {"include_usage": True})


@pytest.mark.parametrize("broken", [[SAID], [SAID, FAILED]], ids=["cut off", "failed inside"])
def test_a_stream_that_broke_off_is_asked_for_again(
    ask: Callable[..., tuple[ProviderResult, list[dict[str, JsonValue]]]],
    broken: list[JsonValue],
) -> None:
    result, bodies = ask(broken, [SAID, ENDED, SPENT])

    assert (result.text, len(bodies)) == ("Eleven", 2)


def test_a_stream_that_always_breaks_off_fails_the_call(
    ask: Callable[..., tuple[ProviderResult, list[dict[str, JsonValue]]]],
) -> None:
    with pytest.raises(ProviderError):
        ask(*[[SAID]] * 20)


@pytest.mark.usefixtures("retry_clock")
def test_a_stream_that_falls_silent_is_asked_for_again(monkeypatch: pytest.MonkeyPatch) -> None:
    whole = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in (SAID, ENDED, SPENT))
    kind = {"Content-Type": "text/event-stream"}
    waiting = [httpx2.ReadTimeout("silent"), httpx2.Response(200, text=whole, headers=kind)]

    def post(url: str, **_: object) -> httpx2.Response:
        answer = waiting.pop(0)
        if isinstance(answer, Exception):
            raise answer
        answer.request = httpx2.Request("POST", url)
        return answer

    monkeypatch.setattr(httpx2, "post", post)
    provider = StreamingProvider(
        timeout=5,
        outage_seconds=OUTAGE_SECONDS,
        gateway_url=URL,
        gateway_token="unused",
    )

    result = provider.generate("m", [{"role": "user", "content": "hi"}], 0.0, 16, None)

    assert (result.text, waiting) == ("Eleven", [])
