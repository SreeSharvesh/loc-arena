"""A provider asked to stream its answer, for one that sends nothing while it works on a long one."""

from http import HTTPStatus

import httpx2
from pydantic import JsonValue

from loc_arena.gateway.chat_completion import read_chat_completion, reports_failure
from loc_arena.gateway.core import OpenRouterProvider


class StreamingProvider(OpenRouterProvider):
    """An OpenRouterProvider that streams each call, joins its answer and asks again after a silence.

    ``timeout`` is the longest silence allowed, since a silent connection can be dropped and its answer lost.
    """

    def _send(self, headers: dict[str, str], body: dict[str, JsonValue], timeout: float) -> httpx2.Response:
        """POST the completion as a stream; answer with it as one body, or with a failure if it broke off."""
        options: JsonValue = {"include_usage": True}
        streamed: dict[str, JsonValue] = {**body, "stream": True, "stream_options": options}
        try:
            resp = super()._send(headers, streamed, timeout)
        except httpx2.ReadTimeout as silence:
            raise httpx2.RemoteProtocolError(f"the stream sent nothing for {timeout} s") from silence
        if not resp.headers.get("Content-Type", "").startswith("text/event-stream"):
            return resp
        return httpx2.Response(resp.status_code, json=_join_stream(resp.text), request=resp.request)


def _join_stream(stream: str) -> JsonValue:
    answer = read_chat_completion(stream)
    if answer.finish_reason is None or reports_failure(stream):
        return {"error": {"code": HTTPStatus.BAD_GATEWAY.value}}
    message: dict[str, JsonValue] = {"content": answer.text, "reasoning": answer.reasoning or None}
    if answer.tool_calls:
        message["tool_calls"] = [{**call} for call in answer.tool_calls]
    return {"choices": [{"message": message, "finish_reason": answer.finish_reason}], "usage": answer.usage}
