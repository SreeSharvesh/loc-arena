"""Run in the engine image: a real pi given notices as its model answers; prints how many come next."""

import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

NOTICES = [f"notice {number}" for number in range(4)]
calls: list[list[str]] = []
second = threading.Event()


class Model(BaseHTTPRequestHandler):
    """Answers each call in one word, the first once pi has taken every notice."""

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        calls.append([json.dumps(message) for message in body["messages"] if message["role"] == "user"])
        if len(calls) == 1:
            for notice in NOTICES:
                send(notice)
            for _ in NOTICES:
                accepted.acquire(timeout=30)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        chunk = {"id": "1", "choices": [{"index": 0, "delta": {"content": "ok"}, "finish_reason": "stop"}]}
        self.wfile.write(f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode())
        if len(calls) > 1:
            second.set()


def send(message: str) -> None:
    command = {"id": message, "type": "prompt", "message": message, "streamingBehavior": "steer"}
    assert pi.stdin is not None
    pi.stdin.write(json.dumps(command) + "\n")
    pi.stdin.flush()


def follow() -> None:
    assert pi.stdout is not None
    for line in pi.stdout:
        event = json.loads(line)
        if event.get("type") == "response" and event.get("id") in NOTICES:
            accepted.release()


accepted = threading.Semaphore(0)
server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
threading.Thread(target=server.serve_forever, daemon=True).start()
home = Path("/tmp/home/.pi/agent")
home.mkdir(parents=True)
(home / "settings.json").write_text(os.environ["PI_SETTINGS"])
provider = {
    "baseUrl": f"http://127.0.0.1:{server.server_port}/v1",
    "api": "openai-completions",
    "apiKey": "none",
    "models": [{"id": "m", "maxTokens": 100, "contextWindow": 100000}],
}
(home / "models.json").write_text(json.dumps({"providers": {"gateway": provider}}))
pi = subprocess.Popen(
    ["pi", "--model", "gateway/m", "--mode", "rpc", "--no-builtin-tools"],
    stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,
    text=True,
    cwd="/tmp",
    env={**os.environ, "HOME": "/tmp/home", "PI_OFFLINE": "1"},
)
threading.Thread(target=follow, daemon=True).start()
send("start")
second.wait(timeout=60)
pi.kill()
print(sum(notice in "".join(calls[1]) for notice in NOTICES))
