"""Which failed model calls are sent again, and after how long."""

from __future__ import annotations

from http import HTTPStatus

import httpx2
from pydantic import BaseModel, ConfigDict, ValidationError

MAX_RETRIES = 5  # bounded retries on a transient response, or on a connection that failed or dropped
BACKOFF_BASE_SECONDS = 2.0  # exponential backoff base; the nth retry waits ~base * 2**n, capped at 30s


class _CompletionPart(BaseModel):
    model_config = ConfigDict(
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - an OpenRouter response holds more fields
    )


class _CompletionError(_CompletionPart):
    code: int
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
            return part.error.code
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


def retry_delay_seconds(resp: httpx2.Response | None, attempt: int) -> float:
    """Seconds to wait before the next retry: the provider's ``Retry-After`` if given, else backoff."""
    retry_after = resp.headers.get("Retry-After") if resp is not None else None
    if retry_after is not None:
        try:
            return min(float(retry_after), 30.0)
        except ValueError:  # ast-grep-ignore: fail-soft-handler - an HTTP date, which backs off as no header
            pass
    return min(BACKOFF_BASE_SECONDS * (2.0**attempt), 30.0)
