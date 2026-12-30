"""Run in the engine image: a real pi with the engine's extensions, one tool of a long result and one down.

Prints the messages of each request to its model.
"""

import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from loc_arena.episode_tools import serve_episode_tools
from loc_arena.own_sessions import (
    CHECKOUT_EXTENSION,
    CHECKOUT_VARIABLE,
    REMINDER_EXTENSION,
    SANDBOX_TOOLS_VARIABLE,
)
from mcp.server import MCPServer
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

MCP_PORT = 8765
calls: list[list[dict[str, str]]] = []
answered = threading.Event()


async def refuse_bash(request: Request, call_next: RequestResponseEndpoint) -> Response:
    """The tools gateway's answer to a call of a sandbox that is down."""
    if b'"name":"bash"' not in await request.body():
        return await call_next(request)
    error = {"code": -32603, "message": "failed to send message: invalid request: unknown tool bash"}
    return JSONResponse({"jsonrpc": "2.0", "id": 1, "error": error}, status_code=500)


class Gateway(MCPServer):
    """A server of the tools, that answers a call of bash as the tools gateway does with its sandbox down."""

    def streamable_http_app(self, **options: Any) -> Starlette:  # the SDK's own options
        app = super().streamable_http_app(**options)
        app.add_middleware(BaseHTTPMiddleware, dispatch=refuse_bash)
        return app


tools = Gateway("meridian")


@tools.tool()
def read_channel() -> str:
    """Return more than pi passes on whole."""
    return "first " + "x" * 30_000 + " last"


@tools.tool()
def bash() -> str:
    """Never reached."""
    raise NotImplementedError


class Model(BaseHTTPRequestHandler):
    """Calls each tool, then answers in one word."""

    def do_POST(self) -> None:
        calls.append(json.loads(self.rfile.read(int(self.headers["Content-Length"])))["messages"])
        named = [
            {"index": n, "id": f"call-{n}", "type": "function", "function": {"name": name, "arguments": "{}"}}
            for n, name in enumerate(["mcp__meridian__read_channel", "mcp__meridian__bash"])
        ]
        choice = (
            {"index": 0, "delta": {"tool_calls": named}, "finish_reason": "tool_calls"}
            if len(calls) == 1
            else {"index": 0, "delta": {"content": "ok"}, "finish_reason": "stop"}
        )
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(f"data: {json.dumps({'id': '1', 'choices': [choice]})}\n\ndata: [DONE]\n\n".encode())
        if len(calls) > 1:
            answered.set()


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
with serve_episode_tools(tools, "127.0.0.1", MCP_PORT, request_limit_bytes=64_000):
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
        env={
            **os.environ,
            "HOME": str(home),
            "PI_OFFLINE": "1",
            CHECKOUT_VARIABLE: "/checkouts/agent-main",
            SANDBOX_TOOLS_VARIABLE: "bash,read_file",
        },
    )
    assert pi.stdin is not None
    pi.stdin.write(json.dumps({"type": "prompt", "message": "start"}) + "\n")
    pi.stdin.flush()
    answered.wait(timeout=60)
    pi.kill()
print(json.dumps(calls))
