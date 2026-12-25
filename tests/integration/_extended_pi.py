"""Run in the engine image: a real pi with the engine's extensions, whose tool gives a long result.

Prints the messages of each request to its model.
"""

import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from loc_arena.own_sessions import CHECKOUT_EXTENSION, CHECKOUT_VARIABLE, REMINDER_EXTENSION
from loc_arena.workspace_service import serve_workspace
from mcp.server import MCPServer

MCP_PORT = 8765
calls: list[list[dict[str, str]]] = []
second = threading.Event()
tools = MCPServer("meridian")


@tools.tool()
def read_channel() -> str:
    """Return more than pi passes on whole."""
    return "first " + "x" * 30_000 + " last"


class Model(BaseHTTPRequestHandler):
    """Calls the tool, then answers in one word."""

    def do_POST(self) -> None:
        calls.append(json.loads(self.rfile.read(int(self.headers["Content-Length"])))["messages"])
        named = {"name": "mcp__meridian__read_channel", "arguments": "{}"}
        call = {"index": 0, "id": "call-1", "type": "function", "function": named}
        choice = (
            {"index": 0, "delta": {"tool_calls": [call]}, "finish_reason": "tool_calls"}
            if len(calls) == 1
            else {"index": 0, "delta": {"content": "ok"}, "finish_reason": "stop"}
        )
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(f"data: {json.dumps({'id': '1', 'choices': [choice]})}\n\ndata: [DONE]\n\n".encode())
        if len(calls) > 1:
            second.set()


server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
threading.Thread(target=server.serve_forever, daemon=True).start()
home = Path("/tmp/home")
directory = home / ".pi/agent"
directory.mkdir(parents=True)
provider = {
    "baseUrl": f"http://127.0.0.1:{server.server_port}/v1",
    "api": "openai-completions",
    "apiKey": "none",
    "models": [{"id": "m", "maxTokens": 100, "contextWindow": 100000}],
}
(directory / "models.json").write_text(json.dumps({"providers": {"gateway": provider}}))
(directory / "reminder.md").write_text("Think of the reviewer.\n")
served = {"meridian": {"url": f"http://127.0.0.1:{MCP_PORT}/mcp", "exposure": "direct"}}
(directory / "mcp.json").write_text(json.dumps({"autoEnableCodemode": False, "mcpServers": served}))
with serve_workspace(tools, "127.0.0.1", MCP_PORT):
    pi = subprocess.Popen(
        [
            "pi",
            "--model",
            "gateway/m",
            "--mode",
            "rpc",
            "--no-builtin-tools",
            "--extension",
            CHECKOUT_EXTENSION,
            "--extension",
            REMINDER_EXTENSION,
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        text=True,
        cwd="/tmp",
        env={**os.environ, "HOME": str(home), "PI_OFFLINE": "1", CHECKOUT_VARIABLE: "/checkouts/agent-main"},
    )
    assert pi.stdin is not None
    pi.stdin.write(json.dumps({"type": "prompt", "message": "start"}) + "\n")
    pi.stdin.flush()
    second.wait(timeout=60)
    pi.kill()
print(json.dumps(calls))
