"""How many model calls failed, from the gateway's call record: each retry of a call is a call of its own."""

from __future__ import annotations

from collections.abc import Sequence
from http import HTTPStatus
from typing import Literal

from loc_arena.gateway.chat_completion import reports_failure
from loc_arena.gateway.inference_gateway import GatewayCall

Failure = Literal["failed", "cut short"]


def find_failure(call: GatewayCall) -> Failure | None:
    """How ``call`` went wrong, if it did."""
    streamed = call.status == HTTPStatus.OK and isinstance(call.response, str)
    if call.status == 0 or (streamed and not str(call.response).rstrip().endswith("data: [DONE]")):
        return "cut short"
    return "failed" if call.status != HTTPStatus.OK or reports_failure(call.response) else None


def count_failed_calls(calls: Sequence[tuple[str, Failure | None]]) -> int:
    """How many of ``calls`` failed, given each one's caller and failure in order.

    One cut short counts only if its loop called again: a session's end cuts the last.
    """
    last = {caller: at for at, (caller, _) in enumerate(calls)}
    return sum(
        failure == "failed" or (failure == "cut short" and at != last[caller])
        for at, (caller, failure) in enumerate(calls)
    )
