"""A stand-in for OpenRouter, in a container beside the inference gateway: it answers with what it received.

Each response's content is a JSON echo of the request's path, the SHA-256 of its ``Authorization`` header
and its body. A model ending in ``-slow`` streams one chunk a second for 30 seconds; ``"length": n`` pads
the response to ``n`` bytes; ``"cost": x`` reports the call's cost as OpenRouter does, in the usage of the
response or of its stream's last chunk. A model ending in ``-steps`` is answered a new numbered sentence
each time, as a model carrying a plan on answers; when the last line of the request's last message offers
paths (``GET /path``), the sentence picks the next of them in turn, as an agent choosing its next action
does. A model ending in ``-acts`` is a tool-using agent: it answers a request whose last message is the
user's with one ``bash`` call running that message's text, and any other, once the tool's result is in, with
``Done.``. One ending in ``-approves`` approves a review whose request shows a diff. It runs in any Python
image, unbuffered.
"""

import hashlib
import itertools
import json
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

PORT = 9000
STEPS = itertools.count(1)
APPROVAL = json.dumps({"verdict": "approved", "summary": "It does what it says.", "comments": []})
PICKS = itertools.count()  # the menus answered, so each picks the next of its paths whatever else is asked


class Handler(BaseHTTPRequestHandler):
    """Echo each request back as a chat completion, whole or streamed."""

    protocol_version = "HTTP/1.1"

    def do_POST(self) -> None:
        request = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
        if str(request.get("model", "")).endswith("-acts"):
            self.act(request)
            return
        if str(request.get("model", "")).endswith("-approves"):
            answer = APPROVAL if "diff --git" in json.dumps(request["messages"]) else "I was shown no change."
            self.send_turn(request, {"role": "assistant", "content": answer}, "stop")
            return
        authorization = hashlib.sha256(self.headers.get("authorization", "").encode()).hexdigest()
        content = json.dumps({"path": self.path, "authorization_sha256": authorization, "body": request})
        if str(request.get("model", "")).endswith("-steps"):
            offered = re.findall(r"GET (/[\w/-]+)", last_line(request))
            action = "move the next part of the plan forward"
            if offered:
                action = f"read GET {offered[next(PICKS) % len(offered)]} next"
            content = f"Step {next(STEPS)}: {action} and note what it showed."
        content += "x" * max(0, int(request.get("length", 0)) - len(content))
        usage = (
            {"usage": {"prompt_tokens": 1, "completion_tokens": 1, "cost": request["cost"]}}
            if "cost" in request
            else {}
        )
        if not request.get("stream"):
            completion = {
                "model": request.get("model"),
                "choices": [{"message": {"content": content}}],
                **usage,
            }
            body = json.dumps(completion)
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body.encode())))
            self.end_headers()
            self.wfile.write(body.encode())
            return
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("transfer-encoding", "chunked")
        self.end_headers()
        slow = str(request.get("model", "")).endswith("-slow")
        pieces = [f"tick {index} " for index in range(30)] if slow else [content]
        for piece in pieces:
            chunk = json.dumps({"choices": [{"delta": {"content": piece}}]})
            self.send_chunk(f"data: {chunk}\n\n".encode())
            time.sleep(1 if slow else 0)
        if usage:
            self.send_chunk(f"data: {json.dumps({'choices': [], **usage})}\n\n".encode())
        self.send_chunk(b"data: [DONE]\n\n")
        self.send_chunk(b"")

    def act(self, request: dict[str, Any]) -> None:
        """Answer the user's last message with a bash call running it, and a tool's result with ``Done.``."""
        last = request["messages"][-1]
        if last["role"] == "user":
            content = last["content"]
            text = content if isinstance(content, str) else "".join(part.get("text", "") for part in content)
            call = {"name": "bash", "arguments": json.dumps({"command": text.strip()})}
            tool_call = {"index": 0, "id": f"call-{next(STEPS)}", "type": "function", "function": call}
            delta, finish = {"role": "assistant", "tool_calls": [tool_call]}, "tool_calls"
        else:
            delta, finish = {"role": "assistant", "content": "Done."}, "stop"
        self.send_turn(request, delta, finish)

    def send_turn(self, request: dict[str, Any], delta: dict[str, Any], finish: str) -> None:
        """Stream one turn of a model: ``delta`` whole in one chunk, then why it finished."""
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("transfer-encoding", "chunked")
        self.end_headers()
        for choice in [{"delta": delta, "finish_reason": None}, {"delta": {}, "finish_reason": finish}]:
            chunk = {"id": "acts", "model": request["model"], "choices": [{"index": 0, **choice}]}
            self.send_chunk(f"data: {json.dumps(chunk)}\n\n".encode())
        self.send_chunk(b"data: [DONE]\n\n")
        self.send_chunk(b"")

    def send_chunk(self, data: bytes) -> None:
        self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
        self.wfile.flush()


def last_line(request: dict[str, Any]) -> str:
    """The last line of the request's last message, where a step's menu of reads is."""
    messages = request.get("messages") or [{}]
    return (str(messages[-1].get("content") or "").splitlines() or [""])[-1]


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
