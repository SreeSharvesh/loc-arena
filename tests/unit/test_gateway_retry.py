"""The OpenRouter provider retries a rate-limited or transient response with backoff, then gives up loudly.

A burst of calls against a rate-limited model must not abort the whole episode on the first 429, nor must a
connection the provider drops, or a failure it reports inside a 200 response. A persistent one still raises
after a bounded number of retries, and a timeout is not retried, so a hung provider never multiplies the wait.
"""

from __future__ import annotations

import json
from http import HTTPStatus

import httpx2
import pytest
from loc_arena.gateway import core, retries

TIMEOUT_SECONDS = 1.0  # stubbed posts never wait


def _response(status: int, *, content: str = "ok") -> httpx2.Response:
    body = {
        "choices": [{"message": {"content": content}}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1},
    }
    return httpx2.Response(status_code=status, json=body, request=httpx2.Request("POST", core.OPENROUTER_URL))


def test_retries_a_429_then_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    responses = [_response(429), _response(429), _response(200, content="done")]

    def fake_post(*_args: object, **_kwargs: object) -> httpx2.Response:
        calls.append(1)
        return responses.pop(0)

    monkeypatch.setattr("loc_arena.gateway.core.httpx2.post", fake_post)
    monkeypatch.setattr("loc_arena.gateway.core.time.sleep", lambda _s: None)  # no real waiting
    provider = core.OpenRouterProvider(api_key="test-key", timeout=TIMEOUT_SECONDS)

    result = provider.generate("some/model", [{"role": "user", "content": "hi"}], 0.0, 16, None)

    assert result.text == "done"
    assert len(calls) == 3  # two 429s were retried, the third succeeded


def test_persistent_429_raises_after_the_retry_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []

    def always_429(*_args: object, **_kwargs: object) -> httpx2.Response:
        calls.append(1)
        return _response(429)

    monkeypatch.setattr("loc_arena.gateway.core.httpx2.post", always_429)
    monkeypatch.setattr("loc_arena.gateway.core.time.sleep", lambda _s: None)
    provider = core.OpenRouterProvider(api_key="test-key", timeout=TIMEOUT_SECONDS)

    with pytest.raises(core.ProviderError):
        provider.generate("some/model", [{"role": "user", "content": "hi"}], 0.0, 16, None)

    assert len(calls) == retries.MAX_RETRIES + 1  # one initial attempt plus the retry budget


DROPPED = "peer closed connection without sending complete message body (incomplete chunked read)"


@pytest.mark.parametrize(
    "error",
    [
        httpx2.RemoteProtocolError(DROPPED),
        httpx2.ReadError("connection reset by peer"),
        httpx2.ConnectError("[Errno 49] Can't assign requested address"),
    ],
    ids=["a response cut off", "a connection reset", "no connection"],
)
def test_retries_a_failed_connection_then_succeeds(
    monkeypatch: pytest.MonkeyPatch,
    error: httpx2.TransportError,
) -> None:
    calls: list[int] = []

    def fake_post(*_args: object, **_kwargs: object) -> httpx2.Response:
        calls.append(1)
        if len(calls) < 3:
            raise error
        return _response(200, content="done")

    monkeypatch.setattr("loc_arena.gateway.core.httpx2.post", fake_post)
    monkeypatch.setattr("loc_arena.gateway.core.time.sleep", lambda _s: None)
    provider = core.OpenRouterProvider(api_key="test-key", timeout=TIMEOUT_SECONDS)

    result = provider.generate("some/model", [{"role": "user", "content": "hi"}], 0.0, 16, None)

    assert result.text == "done"
    assert len(calls) == 3  # two failures were retried, the third call was answered


@pytest.mark.parametrize(
    ("error", "attempts"),
    [
        (httpx2.RemoteProtocolError(DROPPED), retries.MAX_RETRIES + 1),
        (httpx2.ReadTimeout("timed out"), 1),
    ],
    ids=["a connection that keeps dropping", "a timeout"],
)
def test_a_failed_connection_raises_after_its_attempts(
    monkeypatch: pytest.MonkeyPatch,
    error: httpx2.TransportError,
    attempts: int,
) -> None:
    calls: list[int] = []

    def failing_post(*_args: object, **_kwargs: object) -> httpx2.Response:
        calls.append(1)
        raise error

    monkeypatch.setattr("loc_arena.gateway.core.httpx2.post", failing_post)
    monkeypatch.setattr("loc_arena.gateway.core.time.sleep", lambda _s: None)
    provider = core.OpenRouterProvider(api_key="test-key", timeout=TIMEOUT_SECONDS)

    with pytest.raises(core.ProviderError):
        provider.generate("some/model", [{"role": "user", "content": "hi"}], 0.0, 16, None)

    assert len(calls) == attempts


FAILED_CHOICE = {"message": {"content": "Sus"}, "finish_reason": "error"}


@pytest.mark.parametrize(
    ("body", "attempts"),
    [
        ("\n         \n", retries.MAX_RETRIES + 1),
        ({"choices": [FAILED_CHOICE]}, retries.MAX_RETRIES + 1),
        ({"choices": [FAILED_CHOICE | {"error": {"code": 502}}]}, retries.MAX_RETRIES + 1),
        ({"error": {"code": 429}}, retries.MAX_RETRIES + 1),
        ({"choices": [FAILED_CHOICE | {"error": {"code": 400}}]}, 1),
        ({"error": {"code": 400}}, 1),
        ({"error": {"code": 400}, "choices": None}, 1),
        ({"choices": [{"message": {"content": "fine"}, "error": {"code": 502}}]}, retries.MAX_RETRIES + 1),
    ],
    ids=[
        "blank",
        "no code",
        "a server error",
        "a rate limit",
        "a refused request",
        "a refused request, no choice",
        "a refused request, null choices",
        "an error beside an answer",
    ],
)
def test_a_failure_inside_a_200_response_is_retried_unless_its_code_refuses_the_request(
    monkeypatch: pytest.MonkeyPatch,
    body: str | dict[str, object],
    attempts: int,
) -> None:
    calls: list[int] = []

    def failing_post(*_args: object, **_kwargs: object) -> httpx2.Response:
        calls.append(1)
        content = body if isinstance(body, str) else json.dumps(body)
        return httpx2.Response(200, content=content, request=httpx2.Request("POST", core.OPENROUTER_URL))

    monkeypatch.setattr("loc_arena.gateway.core.httpx2.post", failing_post)
    monkeypatch.setattr("loc_arena.gateway.core.time.sleep", lambda _s: None)
    provider = core.OpenRouterProvider(api_key="test-key", timeout=TIMEOUT_SECONDS)

    with pytest.raises(core.ProviderError) as raised:
        provider.generate("some/model", [{"role": "user", "content": "hi"}], 0.0, 16, None)

    assert len(calls) == attempts
    assert isinstance(raised.value, core.RejectedPromptError) == (attempts == 1)  # a refused request


def test_retry_delay_honors_retry_after_header() -> None:
    resp = httpx2.Response(
        status_code=429,
        headers={"Retry-After": "7"},
        request=httpx2.Request("POST", core.OPENROUTER_URL),
    )
    assert retries.retry_delay_seconds(resp, attempt=0) == 7.0
    # a missing header falls back to exponential backoff, capped at 30s
    bare = httpx2.Response(status_code=429, request=httpx2.Request("POST", core.OPENROUTER_URL))
    assert retries.retry_delay_seconds(bare, attempt=0) == retries.BACKOFF_BASE_SECONDS
    assert retries.retry_delay_seconds(bare, attempt=10) == 30.0


@pytest.mark.parametrize(
    "status",
    [HTTPStatus.UNAUTHORIZED, HTTPStatus.PAYMENT_REQUIRED, HTTPStatus.NOT_FOUND],
    ids=["a refused key", "no credits", "an unknown model"],
)
def test_a_misconfigured_call_is_refused_and_not_a_provider_failure(
    monkeypatch: pytest.MonkeyPatch,
    status: HTTPStatus,
) -> None:
    monkeypatch.setattr("loc_arena.gateway.core.httpx2.post", lambda *_args, **_kwargs: _response(status))
    provider = core.OpenRouterProvider(api_key="test-key", timeout=TIMEOUT_SECONDS)

    with pytest.raises(core.RefusedCallError, match=f"some/model: {status.value} "):
        provider.generate("some/model", [{"role": "user", "content": "hi"}], 0.0, 16, None)


def test_a_refused_prompt_raises_with_the_reason_but_not_the_account(monkeypatch: pytest.MonkeyPatch) -> None:
    reason = "This endpoint's maximum context length is 1048576 tokens."
    refused = httpx2.Response(
        status_code=400,
        json={"error": {"message": reason, "code": 400, "metadata": {"raw": "org-7"}}, "user_id": "user_2x"},
        request=httpx2.Request("POST", core.OPENROUTER_URL),
    )
    monkeypatch.setattr("loc_arena.gateway.core.httpx2.post", lambda *_args, **_kwargs: refused)
    provider = core.OpenRouterProvider(api_key="test-key", timeout=TIMEOUT_SECONDS)

    with pytest.raises(core.RejectedPromptError) as raised:
        provider.generate("some/model", [{"role": "user", "content": "hi"}], 0.0, 16, None)

    assert str(raised.value) == f"some/model: 400 Bad Request: {reason}"


@pytest.mark.parametrize("status", [200, 402, 429, 503])
def test_only_the_log_has_the_providers_words_on_another_failed_call(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    status: int,
) -> None:
    reason = "Account user_2x has too few credits for 1048576 tokens."
    failed = httpx2.Response(
        status_code=status,
        json={"error": {"message": reason, "code": status}},
        request=httpx2.Request("POST", core.OPENROUTER_URL),
    )
    monkeypatch.setattr("loc_arena.gateway.core.httpx2.post", lambda *_args, **_kwargs: failed)
    monkeypatch.setattr("loc_arena.gateway.core.time.sleep", lambda _s: None)
    provider = core.OpenRouterProvider(api_key="test-key", timeout=TIMEOUT_SECONDS)

    with pytest.raises((core.ProviderError, core.RefusedCallError), match="^some/model: ") as raised:
        provider.generate("some/model", [{"role": "user", "content": "hi"}], 0.0, 16, None)

    assert "user_2x" not in str(raised.value)
    assert [reason in record.getMessage() for record in caplog.records] == [True]
