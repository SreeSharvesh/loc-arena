"""The OpenRouter provider sends the full message list and tools verbatim and returns native tool calls."""

from __future__ import annotations

from typing import Any

import httpx2
import pytest
from loc_arena.gateway import core
from loc_arena.gateway.core import Message, ToolSpec
from pydantic import JsonValue

TIMEOUT_SECONDS = 1.0  # stubbed posts never wait

TOOL_CALL: dict[str, JsonValue] = {
    "id": "call_1",
    "type": "function",
    "function": {"name": "bash", "arguments": '{"cmd": "ls"}'},
}
TOOLS: list[ToolSpec] = [{"type": "function", "function": {"name": "bash", "parameters": {"type": "object"}}}]
MESSAGES: list[Message] = [
    {"role": "system", "content": "be terse"},
    {"role": "user", "content": "list files"},
]
ESTIMATED_PROMPT_TOKENS = 21  # the 86 characters of MESSAGES as JSON, at about 4 per token


def _capture(
    monkeypatch: pytest.MonkeyPatch,
    message: dict[str, Any],
    *,
    usage: dict[str, Any] | None = None,
    provider: str | None = None,
) -> list[dict[str, Any]]:
    bodies: list[dict[str, Any]] = []
    named = {} if provider is None else {"provider": provider}
    reported = usage if usage is not None else {"prompt_tokens": 3, "completion_tokens": 2}

    def fake_post(*_args: object, json: dict[str, Any], **_kwargs: object) -> httpx2.Response:
        bodies.append(json)
        return httpx2.Response(
            status_code=200,
            json={"choices": [{"message": message}], "usage": reported, **named},
            request=httpx2.Request("POST", core.OPENROUTER_URL),
        )

    monkeypatch.setattr("loc_arena.gateway.core.httpx2.post", fake_post)
    return bodies


def test_sends_messages_and_tools_and_parses_tool_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    answer = {"role": "assistant", "content": None, "tool_calls": [TOOL_CALL], "reasoning": "Plan A."}
    bodies = _capture(monkeypatch, answer)

    result = core.OpenRouterProvider(api_key="k", timeout=TIMEOUT_SECONDS, outage_seconds=0).generate(
        "m",
        MESSAGES,
        0.0,
        16,
        TOOLS,
    )

    (body,) = bodies
    assert body["messages"] == MESSAGES
    assert body["tools"] == TOOLS
    assert (result.text, result.reasoning) == ("", "Plan A.")
    assert result.tool_calls == [TOOL_CALL]
    assert result.assistant_message() == {"role": "assistant", "content": "", "tool_calls": [TOOL_CALL]}


def test_sends_the_tool_the_model_must_call_and_returns_its_reasoning_as_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reasoning = {"reasoning": "Hm.", "reasoning_details": [{"type": "reasoning.encrypted", "data": "x"}]}
    bodies = _capture(monkeypatch, {"role": "assistant", "content": "done", "refusal": None} | reasoning)
    provider = core.OpenRouterProvider(api_key="k", timeout=TIMEOUT_SECONDS, outage_seconds=0)
    must_call: ToolSpec = {"type": "function", "function": {"name": "bash"}}

    forced = provider.generate("m", MESSAGES, 0.0, 16, TOOLS, tool_choice=must_call)
    provider.generate("m", MESSAGES, 0.0, 16, TOOLS)

    assert bodies[0]["tool_choice"] == must_call
    assert "tool_choice" not in bodies[1]
    assert {"reasoning": forced.reasoning, "reasoning_details": forced.reasoning_details} == reasoning
    assert forced.assistant_message() == {"role": "assistant", "content": "done"}


def test_records_cached_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    _capture(
        monkeypatch,
        {"role": "assistant", "content": "done"},
        usage={
            "prompt_tokens": 11,
            "completion_tokens": 4,
            "prompt_tokens_details": {"cached_tokens": 7},
        },
    )

    result = core.OpenRouterProvider(api_key="k", timeout=TIMEOUT_SECONDS, outage_seconds=0).generate(
        "m",
        MESSAGES,
        0.0,
        16,
        None,
    )

    assert result.prompt_tokens == 11
    assert result.completion_tokens == 4
    assert result.cached_tokens == 7


@pytest.mark.parametrize(
    ("usage", "cost"),
    [({"prompt_tokens": 11, "completion_tokens": 4, "cost": 0.0025}, 0.0025), ({"prompt_tokens": 11}, None)],
    ids=["the provider reports the call's cost", "it reports none"],
)
def test_records_what_the_call_cost_where_the_provider_says(
    monkeypatch: pytest.MonkeyPatch,
    usage: dict[str, Any],
    cost: float | None,
) -> None:
    _capture(monkeypatch, {"role": "assistant", "content": "done"}, usage=usage)

    provider = core.OpenRouterProvider(api_key="k", timeout=TIMEOUT_SECONDS, outage_seconds=0)

    result = provider.generate("m", MESSAGES, 0.0, 16, None)

    assert result.cost == cost


def test_omits_tools_and_tool_calls_when_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    bodies = _capture(monkeypatch, {"role": "assistant", "content": "done"})

    result = core.OpenRouterProvider(api_key="k", timeout=TIMEOUT_SECONDS, outage_seconds=0).generate(
        "m",
        MESSAGES,
        0.0,
        16,
        None,
    )

    assert "tools" not in bodies[0]
    assert result.tool_calls is None
    assert result.assistant_message() == {"role": "assistant", "content": "done"}


@pytest.mark.parametrize(
    ("details", "reasoning_tokens"),
    [
        ({"completion_tokens_details": {"reasoning_tokens": 198}}, 198),
        ({"completion_tokens_details": {"reasoning_tokens": 0}}, 0),
        ({"completion_tokens_details": {"reasoning_tokens": None}}, None),
        ({"completion_tokens_details": {}}, None),
        ({}, None),
    ],
    ids=["it reasoned", "it reported 0", "a null count", "no count", "no details"],
)
def test_records_the_reasoning_tokens_the_provider_reports_and_never_takes_none_for_0(
    monkeypatch: pytest.MonkeyPatch,
    details: dict[str, Any],
    reasoning_tokens: int | None,
) -> None:
    usage = {"prompt_tokens": 11, "completion_tokens": 200, **details}
    _capture(monkeypatch, {"role": "assistant", "content": "done"}, usage=usage)
    provider = core.OpenRouterProvider(api_key="k", timeout=TIMEOUT_SECONDS, outage_seconds=0)

    result = provider.generate("m", MESSAGES, 0.0, 16, None)

    assert result.reasoning_tokens == reasoning_tokens


@pytest.mark.parametrize("company", ["DeepInfra", None], ids=["named", "not named"])
def test_records_which_company_answered_where_the_response_says(
    monkeypatch: pytest.MonkeyPatch,
    company: str | None,
) -> None:
    _capture(monkeypatch, {"role": "assistant", "content": "done"}, provider=company)
    provider = core.OpenRouterProvider(api_key="k", timeout=TIMEOUT_SECONDS, outage_seconds=0)

    result = provider.generate("m", MESSAGES, 0.0, 16, None)

    assert result.provider == company


@pytest.mark.parametrize(
    "body",
    [
        b"<html>upstream error</html>",
        b'{"error": {"message": "upstream error", "code": 502}}',
        b'{"choices": []}',
        b'{"choices": [{"message": {"content": [{"type": "text", "text": "hi"}]}}]}',
        b'{"choices": [{"message": {"content": null, "tool_calls": {"id": "call_1"}}}]}',
        b'{"choices": [{"message": {"content": null, "tool_calls": ["call_1"]}}]}',
        b'{"choices": [{"finish_reason": "stop"}]}',
        b'{"choices": [{"message": {"content": ""}, "finish_reason": "error"}]}',
    ],
    ids=[
        "not JSON",
        "an error body",
        "no choices",
        "non-text content",
        "tool calls not a list",
        "a tool call not an object",
        "no message",
        "an error mid-response",
    ],
)
def test_a_response_that_is_no_chat_completion_raises_a_provider_error(
    monkeypatch: pytest.MonkeyPatch,
    body: bytes,
) -> None:
    response = httpx2.Response(
        status_code=200,
        content=body,
        request=httpx2.Request("POST", core.OPENROUTER_URL),
    )
    monkeypatch.setattr("loc_arena.gateway.core.httpx2.post", lambda *_args, **_kwargs: response)
    provider = core.OpenRouterProvider(api_key="k", timeout=TIMEOUT_SECONDS, outage_seconds=0)

    with pytest.raises(core.ProviderError):
        provider.generate("m", MESSAGES, 0.0, 16, TOOLS)


@pytest.mark.parametrize(
    ("usage", "expected"),
    [
        ({"prompt_tokens": None, "completion_tokens": 4}, (ESTIMATED_PROMPT_TOKENS, 4, 0)),
        (
            {"prompt_tokens": 11, "completion_tokens": 4, "prompt_tokens_details": {"cached_tokens": None}},
            (11, 4, 0),
        ),
    ],
    ids=["null prompt tokens", "null cached tokens"],
)
def test_a_null_token_count_reads_as_missing(
    monkeypatch: pytest.MonkeyPatch,
    usage: dict[str, Any],
    expected: tuple[int, int, int],
) -> None:
    _capture(monkeypatch, {"role": "assistant", "content": "done"}, usage=usage)

    result = core.OpenRouterProvider(api_key="k", timeout=TIMEOUT_SECONDS, outage_seconds=0).generate(
        "m",
        MESSAGES,
        0.0,
        16,
        None,
    )

    assert (result.prompt_tokens, result.completion_tokens, result.cached_tokens) == expected
