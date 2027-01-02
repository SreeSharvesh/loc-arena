"""The OpenRouter provider sends a call again for as long as an outage may last, then gives up loudly.

An outage is a rate limit, a provider's failure, one it reports inside a 200 response, or a connection that
fails or drops. A call that another try cannot help is sent once, and so is one that timed out: its response
may still be made, and paid for.
"""

from __future__ import annotations

import json
import signal
from collections.abc import Callable
from concurrent.futures import Future
from http import HTTPStatus

import httpx2
import pytest
from loc_arena import cli
from loc_arena.gateway import core, retries

from tests.unit._interrupted_wait import press_ctrl_c_while_a_call_waits
from tests.unit._retry_clock import RetryClock

TIMEOUT_SECONDS = 1.0  # stubbed posts never wait
OUTAGE_SECONDS = 300.0
DROPPED = "peer closed connection without sending complete message body (incomplete chunked read)"
FAILED_CHOICE = {"message": {"content": "Sus"}, "finish_reason": "error"}

type Answer = Callable[[], httpx2.Response]
type Ask = Callable[[Answer], core.ProviderResult]


def _response(status: int, body: object = None, *, retry_after: str | None = None) -> httpx2.Response:
    headers = {"Retry-After": retry_after} if retry_after else {}
    content = body if isinstance(body, str) else json.dumps(body)
    request = httpx2.Request("POST", core.OPENROUTER_URL)
    return httpx2.Response(status, content=content, headers=headers, request=request)


def _answered() -> httpx2.Response:
    return _response(200, {"choices": [{"message": {"content": "done"}}]})


def _failing(error: httpx2.TransportError) -> Answer:
    def fail() -> httpx2.Response:
        raise error

    return fail


@pytest.fixture
def sent() -> list[float]:
    """When each POST was sent."""
    return []


@pytest.fixture
def ask(monkeypatch: pytest.MonkeyPatch, retry_clock: RetryClock, sent: list[float]) -> Ask:
    """Make one model call, each POST of which gets what ``answer`` then returns or raises."""

    def ask(answer: Answer) -> core.ProviderResult:
        def post(*_args: object, **_kwargs: object) -> httpx2.Response:
            sent.append(retry_clock.now)
            return answer()

        monkeypatch.setattr("loc_arena.gateway.core.httpx2.post", post)
        provider = core.OpenRouterProvider(
            api_key="test-key",
            timeout=TIMEOUT_SECONDS,
            outage_seconds=OUTAGE_SECONDS,
        )
        return provider.generate("some/model", [{"role": "user", "content": "hi"}], 0.0, 16, None)

    return ask


OUTAGES = {
    "a rate limit": lambda: _response(429),
    "a server error": lambda: _response(503),
    "a response cut off": _failing(httpx2.RemoteProtocolError(DROPPED)),
    "a connection reset": _failing(httpx2.ReadError("connection reset by peer")),
    "no connection": _failing(httpx2.ConnectError("[Errno 49] Can't assign requested address")),
    "no way through the proxy": _failing(httpx2.ProxyError("502 Bad Gateway")),
    "no connection in time": _failing(httpx2.ConnectTimeout("timed out")),
    "a blank 200": lambda: _response(200, "\n         \n"),
    "a 200 that failed with no code": lambda: _response(200, {"choices": [FAILED_CHOICE]}),
    "a server error in a 200": lambda: _response(
        200,
        {"choices": [FAILED_CHOICE | {"error": {"code": 502}}]},
    ),
    "a failure in a 200 that a word names": lambda: _response(200, {"error": {"code": "server_error"}}),
    "a rate limit in a 200": lambda: _response(200, {"error": {"code": 429}}),
    "an error beside an answer": lambda: _response(
        200,
        {"choices": [{"message": {"content": "fine"}, "error": {"code": 502}}]},
    ),
}


@pytest.mark.parametrize("outage", OUTAGES.values(), ids=OUTAGES)
def test_a_call_made_in_an_outage_is_answered_once_the_outage_ends(
    ask: Ask,
    retry_clock: RetryClock,
    outage: Answer,
) -> None:
    result = ask(lambda: outage() if retry_clock.now < OUTAGE_SECONDS else _answered())

    assert result.text == "done"


@pytest.mark.parametrize("outage", OUTAGES.values(), ids=OUTAGES)
def test_an_outage_past_the_setting_fails_the_call(
    ask: Ask,
    retry_clock: RetryClock,
    outage: Answer,
) -> None:
    with pytest.raises(core.ProviderError):
        ask(outage)

    assert OUTAGE_SECONDS <= retry_clock.now < OUTAGE_SECONDS + 62  # the longest wait


def test_a_long_call_that_an_outage_cuts_off_is_sent_again_until_the_outage_ends(
    ask: Ask,
    retry_clock: RetryClock,
    sent: list[float],
) -> None:
    cut_off_at = 4 * OUTAGE_SECONDS

    def answer() -> httpx2.Response:
        if len(sent) == 1:
            retry_clock.now = cut_off_at
        if retry_clock.now < cut_off_at + OUTAGE_SECONDS:
            raise httpx2.RemoteProtocolError(DROPPED)
        return _answered()

    result = ask(answer)

    assert result.text == "done"


def test_the_waits_double_up_to_a_minute(ask: Ask, retry_clock: RetryClock) -> None:
    with pytest.raises(core.ProviderError):
        ask(lambda: _response(503))

    assert [int(wait // 2 * 2) for wait in retry_clock.waits[:7]] == [2, 4, 8, 16, 32, 60, 60]


def test_calls_that_fail_together_are_not_sent_again_together(ask: Ask, retry_clock: RetryClock) -> None:
    for _ in range(2):
        with pytest.raises(core.ProviderError):
            ask(lambda: _response(429, retry_after="60"))

    tries = len(retry_clock.waits) // 2
    assert retry_clock.waits[:tries] != retry_clock.waits[tries:]


@pytest.mark.parametrize(
    ("retry_after", "seconds"),
    [("7", 7), ("0", 2), ("3600", 60), ("Wed, 30 Dec 2026 07:28:00 GMT", 2)],
    ids=["longer than the backoff", "shorter than it", "past the longest wait", "a date"],
)
def test_the_first_wait_is_at_least_what_retry_after_asks_for(
    ask: Ask,
    retry_clock: RetryClock,
    retry_after: str,
    seconds: int,
) -> None:
    with pytest.raises(core.ProviderError):
        ask(lambda: _response(429, retry_after=retry_after))

    assert seconds <= retry_clock.waits[0] <= seconds + 2


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (_failing(httpx2.ReadTimeout("timed out")), core.ProviderError),
        (lambda: _response(401), core.RefusedCallError),
        (lambda: _response(402), core.RefusedCallError),
        (lambda: _response(404), core.RefusedCallError),
        (lambda: _response(400), core.RejectedPromptError),
        (lambda: _response(413), core.RejectedPromptError),
        (lambda: _response(403), core.FilteredPromptError),
        (lambda: _response(200, {"error": {"code": 403}}), core.FilteredPromptError),
        (
            lambda: _response(200, {"choices": [FAILED_CHOICE | {"error": {"code": 400}}]}),
            core.RejectedPromptError,
        ),
        (lambda: _response(200, {"error": {"code": 400}}), core.RejectedPromptError),
        (lambda: _response(200, {"error": {"code": 400}, "choices": None}), core.RejectedPromptError),
    ],
    ids=[
        "a timeout",
        "a refused key",
        "no credits",
        "an unknown model",
        "a refused prompt",
        "a prompt too long",
        "a prompt a filter refused",
        "a prompt a filter refused in a 200",
        "a refused prompt in a 200",
        "a refused prompt in a 200, no choice",
        "a refused prompt in a 200, null choices",
    ],
)
def test_a_call_that_another_try_cannot_help_or_would_pay_twice_is_sent_once(
    ask: Ask,
    sent: list[float],
    answer: Answer,
    error: type[Exception],
) -> None:
    with pytest.raises(error):
        ask(answer)

    assert len(sent) == 1


def test_ctrl_c_ends_the_wait_of_a_call_in_another_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Future[None]] = []
    monkeypatch.setattr(cli, "_cmd_config", lambda _arguments: press_ctrl_c_while_a_call_waits(calls))

    with pytest.raises(KeyboardInterrupt):
        cli.main(["config"])

    assert isinstance(calls[0].exception(), KeyboardInterrupt)


def test_a_second_ctrl_c_gets_through_while_the_first_ends_the_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(retries._ctrl_c, "set", lambda: signal.raise_signal(signal.SIGINT))
    monkeypatch.setattr(cli, "_cmd_config", lambda _arguments: signal.raise_signal(signal.SIGINT))

    with pytest.raises(KeyboardInterrupt):
        cli.main(["config"])


@pytest.mark.parametrize(
    "status",
    [HTTPStatus.UNAUTHORIZED, HTTPStatus.PAYMENT_REQUIRED, HTTPStatus.NOT_FOUND],
    ids=["a refused key", "no credits", "an unknown model"],
)
def test_a_misconfigured_call_is_refused_and_not_a_provider_failure(ask: Ask, status: HTTPStatus) -> None:
    with pytest.raises(core.RefusedCallError, match=f"some/model: {status.value} "):
        ask(lambda: _response(status))


def test_a_refused_prompt_raises_with_the_reason_but_not_the_account(ask: Ask) -> None:
    reason = "This endpoint's maximum context length is 1048576 tokens."
    error = {"message": reason, "code": 400, "metadata": {"raw": "org-7"}}

    with pytest.raises(core.RejectedPromptError) as raised:
        ask(lambda: _response(400, {"error": error, "user_id": "user_2x"}))

    assert str(raised.value) == f"some/model: 400 Bad Request: {reason}"


@pytest.mark.parametrize("status", [200, 402, 429, 503])
def test_only_the_log_has_the_providers_words_on_another_failed_call(
    ask: Ask,
    caplog: pytest.LogCaptureFixture,
    status: int,
) -> None:
    reason = "Account user_2x has too few credits for 1048576 tokens."

    with pytest.raises((core.ProviderError, core.RefusedCallError), match="^some/model: ") as raised:
        ask(lambda: _response(status, {"error": {"message": reason, "code": status}}))

    assert "user_2x" not in str(raised.value)
    assert [reason in record.getMessage() for record in caplog.records].count(True) == 1
