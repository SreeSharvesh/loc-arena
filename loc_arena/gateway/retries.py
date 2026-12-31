"""Which failed model calls are sent again, after how long, and until when."""

from __future__ import annotations

import logging
import signal
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from http import HTTPStatus
from types import FrameType

import httpx2
import tenacity
from pydantic import BaseModel, ConfigDict, ValidationError

_LOGGER = logging.getLogger(__name__)
_LONGEST_WAIT_SECONDS = 60
_BACKOFF = tenacity.wait_exponential(multiplier=2, max=_LONGEST_WAIT_SECONDS)
# Not a timeout once the call is sent: its response may still be made, and paid for.
_FAILED_CONNECTIONS = (
    httpx2.ConnectTimeout,
    httpx2.NetworkError,
    httpx2.ProxyError,
    httpx2.RemoteProtocolError,
)
_ctrl_c = threading.Event()


class _CompletionPart(BaseModel):
    model_config = ConfigDict(
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - an OpenRouter response holds more fields
    )


class _CompletionError(_CompletionPart):
    code: int | str  # a provider's own may be a word, such as "server_error"
    message: str = ""


class _CompletionFailure(_CompletionPart):
    """Where a 200 response reports that the provider failed: on the completion itself or on its choice."""

    error: _CompletionError | None = None
    finish_reason: str | None = None
    choices: list[_CompletionFailure] | None = None


def read_outcome_status(resp: httpx2.Response) -> int:
    """The response's status or, where a 200 holds a provider's failure, that failure's code."""
    if resp.status_code != HTTPStatus.OK:
        return resp.status_code
    try:
        completion = _CompletionFailure.model_validate_json(resp.content)
    except ValidationError as error:
        # An upstream's error page, or the blank space sent while the model is awaited, is no JSON at all.
        not_json = error.errors()[0]["type"] == "json_invalid"
        return HTTPStatus.BAD_GATEWAY if not_json else resp.status_code
    for part in (completion, *(completion.choices or [])):
        if part.error is not None:
            return part.error.code if isinstance(part.error.code, int) else HTTPStatus.BAD_GATEWAY
        if part.finish_reason == "error":
            return HTTPStatus.BAD_GATEWAY
    return resp.status_code


def read_refusal(resp: httpx2.Response) -> str:
    """OpenRouter's one line on a failed call, without the provider's own body and our account beside it."""
    try:
        error = _CompletionFailure.model_validate_json(resp.content).error
    except ValidationError:  # ast-grep-ignore: fail-soft-handler - a proxy's error page, which the log has
        return ""
    return error.message if error else ""


def is_transient(resp: httpx2.Response) -> bool:
    """Whether the same call may succeed if sent again: a rate limit or a provider's failure."""
    status = read_outcome_status(resp)
    return status == HTTPStatus.TOO_MANY_REQUESTS or status >= HTTPStatus.INTERNAL_SERVER_ERROR


def ride_out_outage(seconds: float) -> tenacity.Retrying:
    """Sends a call again for ``seconds`` after an outage first failed it, then gives its last outcome."""
    return tenacity.Retrying(
        retry=tenacity.retry_if_exception_type(_FAILED_CONNECTIONS) | tenacity.retry_if_result(is_transient),
        # Calls that failed together are not all sent again together.
        wait=tenacity.wait_combine(_wait_as_asked, tenacity.wait_random(max=2)),
        after=_count_from_the_first_failure,
        stop=tenacity.stop_after_delay(seconds),
        before_sleep=tenacity.before_sleep_log(_LOGGER, logging.WARNING),
        sleep=wait_unless_interrupted,
        retry_error_callback=lambda state: state.outcome.result() if state.outcome else None,
    )


def _wait_as_asked(state: tenacity.RetryCallState) -> float:
    """The backoff, or the longer wait that a ``Retry-After`` in seconds asks for, up to the longest."""
    answered = state.outcome is not None and not state.outcome.failed
    asked = state.outcome.result().headers.get("Retry-After", "") if answered else ""
    return max(_BACKOFF(state), min(int(asked), _LONGEST_WAIT_SECONDS) if asked.isdecimal() else 0)


def _count_from_the_first_failure(state: tenacity.RetryCallState) -> None:
    """A call can take minutes before the outage cuts it off."""
    if state.attempt_number == 1 and state.outcome_timestamp is not None:
        state.start_time = state.outcome_timestamp


def wait_unless_interrupted(seconds: float) -> None:
    """Sleep, in any thread; Ctrl-C ends it as it ends the main thread's (``end_waits_on_ctrl_c``)."""
    if threading.current_thread() is threading.main_thread():
        time.sleep(seconds)  # on the event, it could hold the lock that its own signal handler then waits for
    elif _ctrl_c.wait(seconds):
        raise KeyboardInterrupt


@contextmanager
def end_waits_on_ctrl_c() -> Generator[None]:
    """Have Ctrl-C end the waits of every thread, which Python alone would do in the main thread only."""
    interrupt_main = signal.getsignal(signal.SIGINT)
    if interrupt_main is not signal.default_int_handler:  # ignored, as in a shell's background job
        yield
        return

    def interrupt(number: int, frame: FrameType | None) -> None:
        signal.signal(signal.SIGINT, interrupt_main)  # a second Ctrl-C must not enter this one's set()
        _ctrl_c.set()
        signal.default_int_handler(number, frame)

    signal.signal(signal.SIGINT, interrupt)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, interrupt_main)
        _ctrl_c.clear()
