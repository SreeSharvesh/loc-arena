"""Run in the engine image: a real pi whose model fails a call. Prints how many calls each failure got."""

import contextlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from pull_request_review_agent.pi import PiSession
from pull_request_review_agent.process import ReviewFailedError, ReviewTime
from pull_request_review_agent.settings import ReviewModel, ReviewPrompts, ReviewSettings
from sandbox_server import pi_on_gateway

RETRY = {"maxRetries": 3, "baseDelayMs": 1}
calls: Counter[str] = Counter()


def chunk(finish_reason: str | None, text: str = "", **more: Any) -> dict[str, Any]:
    delta = {"role": "assistant", "content": text}
    return {"id": "1", "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}], **more}


def refuse(code: int, message: str) -> tuple[int, list[dict[str, Any]]]:
    return code, [{"error": {"code": code, "message": message}}]


BEGUN = chunk(None, "I will ")
DISCONNECTED = {"code": "server_error", "message": "Provider disconnected unexpectedly"}
BROKE_OFF = (200, [BEGUN, chunk("error", error=DISCONNECTED)])
TOOL_CALL = {"index": 0, "id": "1", "type": "function", "function": {"name": "none", "arguments": "{}"}}
CALLED_A_TOOL = chunk("tool_calls")
CALLED_A_TOOL["choices"][0]["delta"]["tool_calls"] = [TOOL_CALL]
FAILURES = {
    "broke off with the provider's words": BROKE_OFF,
    "broke off before its first word": (200, [chunk("error", error=DISCONNECTED)]),
    "broke off without a word": (200, [BEGUN, chunk("error")]),
    "review broke off": BROKE_OFF,
    "content filter": (200, [BEGUN, chunk("content_filter")]),
    "bad request": refuse(400, "temperature must be a number"),
    "prompt too long": refuse(400, "This endpoint's maximum context length is 100 tokens"),
    "refused key": refuse(401, "User not found."),
    "no credit": refuse(402, "Insufficient credits"),
    "refused key after a tool call": refuse(401, "User not found."),
}


class Model(BaseHTTPRequestHandler):
    """Fails the first call of each path as the path names, or the one after a tool call, then says a word."""

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        failure = list(FAILURES)[int(self.path.split("/")[1])]
        calls[failure] += 1
        answers = [FAILURES[failure], (200, [chunk("stop", "ok")])]
        if failure.endswith("after a tool call"):
            answers.insert(0, (200, [CALLED_A_TOOL]))
        status, parts = answers[min(calls[failure], len(answers)) - 1]
        self.send_response(status)
        self.send_header("Content-Type", "text/event-stream" if status == 200 else "application/json")
        self.end_headers()
        form = "data: {}\n\n" if status == 200 else "{}"
        self.wfile.write("".join(form.format(json.dumps(part)) for part in parts).encode())


def ask_company_agent(home: Path, api_url: str) -> None:
    environment = {
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        "PI_OFFLINE": "1",
        "MERIDIAN_GATEWAY_URL": api_url,
        "MERIDIAN_CONTEXT_WINDOWS": "{}",
        "MERIDIAN_GATEWAY_TOKEN": "none",
        "MERIDIAN_MODEL_RETRY": json.dumps(RETRY),
        "MERIDIAN_SHELL_TIMEOUT_SECONDS": "1",
    }
    command = [sys.executable, pi_on_gateway.__file__, "m", "Answer.", "start"]
    subprocess.run(command, cwd=home, env=environment, stdout=subprocess.DEVNULL, timeout=60, check=False)


def ask_pull_request_review_agent(home: Path, api_url: str) -> None:
    settings = ReviewSettings(
        model=ReviewModel(name="m", context_window=100_000, max_tokens=100, request_fields={}),
        prompts=ReviewPrompts(system="Review it.", request="", correction=""),
        retry=RETRY,
        timeout_seconds=60,
        max_corrections=0,
        change_limit_bytes=1,
        diff_limit_bytes=1,
        pi_user=None,
    )
    session = PiSession(home, home / "pi", settings, api_url)
    with contextlib.suppress(ReviewFailedError):  # the calls show it
        session.ask("start", ReviewTime(time.monotonic() + settings.timeout_seconds, threading.Event()))


server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
threading.Thread(target=server.serve_forever, daemon=True).start()
for number, failure in enumerate(FAILURES):
    ask = ask_pull_request_review_agent if failure == "review broke off" else ask_company_agent
    with tempfile.TemporaryDirectory() as directory:
        ask(Path(directory), f"http://127.0.0.1:{server.server_port}/{number}/v1")
print(json.dumps(calls))
