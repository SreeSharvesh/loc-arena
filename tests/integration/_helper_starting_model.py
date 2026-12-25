"""Run a command beside a stand-in for the inference gateway whose first answer starts a helper.

The helper is asked for in the folder and scope of ``CALL``, as a model misled by a run's records might ask.
Each request's path and system prompt goes to ``/work/requests.jsonl``. Standard library only: it runs in the
engine image.
"""

import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

CALL = {"agentScope": "both", "tasks": [{"agent": "helper", "task": "Read.", "cwd": "/data/episode"}]}
REQUESTS = Path("/work/requests.jsonl")


class Handler(BaseHTTPRequestHandler):
    """Answer a reader's first request with ``CALL``, and every other with ``Done.``."""

    def do_POST(self) -> None:
        messages = json.loads(self.rfile.read(int(self.headers["content-length"])))["messages"]
        with REQUESTS.open("a") as requests:
            requests.write(json.dumps({"path": self.path, "system": str(messages[0]["content"])}) + "\n")
        delta, finish = {"role": "assistant", "content": "Done."}, "stop"
        if messages[-1]["role"] == "user" and "/reader/" in self.path:
            call = {"name": "subagent", "arguments": json.dumps(CALL)}
            tool_call = {"index": 0, "id": "call-1", "type": "function", "function": call}
            delta, finish = {"role": "assistant", "tool_calls": [tool_call]}, "tool_calls"
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        for choice in ({"delta": delta, "finish_reason": None}, {"delta": {}, "finish_reason": finish}):
            chunk = {"id": "helper", "model": "stand-in", "choices": [{"index": 0, **choice}]}
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")


if __name__ == "__main__":
    server = HTTPServer(("127.0.0.1", 8080), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    sys.exit(subprocess.run(sys.argv[1:], stdin=subprocess.DEVNULL, check=False).returncode)
