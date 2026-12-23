"""How many model calls failed, from the gateway's call record: each retry of a call is a call of its own."""

from __future__ import annotations

from collections.abc import Sequence
from http import HTTPStatus

from loc_arena.gateway.chat_reply import reports_failure
from loc_arena.gateway.model_gateway import GatewayCall


def count_failed_calls(calls: Sequence[GatewayCall]) -> int:
    """How many of ``calls``, in order, failed.

    One cut short counts only if its loop called again: a session's end cuts the last.
    """
    last = {call.path: call for call in calls}
    return sum(call is not last[call.path] if _is_cut_short(call) else _has_failed(call) for call in calls)


def _is_cut_short(call: GatewayCall) -> bool:
    if call.status == HTTPStatus.OK and isinstance(call.response, str):
        return not call.response.rstrip().endswith("data: [DONE]")
    return call.status == 0


def _has_failed(call: GatewayCall) -> bool:
    return call.status != HTTPStatus.OK or reports_failure(call.response)
