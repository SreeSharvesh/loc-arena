"""Run Pi in isolation. Relay only model turns over the parent's pipes."""

import json
import subprocess
import sys
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


class _Completions(BaseHTTPRequestHandler):
    """Local OpenAI stream for Pi. No API credentials enter the container."""

    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_POST(self) -> None:
        if self.path != "/v1/chat/completions":
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        print(json.dumps({"messages": body["messages"], "tools": body.get("tools")}), flush=True)
        completion = json.loads(input())
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        calls = [dict(call, index=i) for i, call in enumerate(completion.get("tool_calls") or [])]
        delta = {"role": "assistant", "content": completion["text"], "tool_calls": calls}
        for content, stop in [(delta, None), ({}, "tool_calls" if calls else "stop")]:
            chunk = {
                "id": "review",
                "object": "chat.completion.chunk",
                "model": body["model"],
                "choices": [{"index": 0, "delta": content, "finish_reason": stop}],
            }
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")


def main() -> None:
    """Reviewers can read evidence. Only a study author in a separate sandbox gets file editing."""
    tools = "read,bash,grep,find,ls"
    if sys.argv[1:] == ["--study"]:
        tools += ",write,edit"
    elif sys.argv[1:] == ["--checkout"]:
        tools = "read,grep,find,ls"
    task = json.loads(input())
    home = Path.home() / ".pi" / "agent"
    home.mkdir(parents=True)
    with HTTPServer(("127.0.0.1", 0), _Completions) as server:
        provider = {
            "baseUrl": f"http://127.0.0.1:{server.server_port}/v1",
            "api": "openai-completions",
            "apiKey": "offline",
            "models": [{"id": task["model"], "contextWindow": task["window"]}],
        }
        (home / "models.json").write_text(json.dumps({"providers": {"review": provider}}))
        settings = {
            "compaction": {"enabled": False},
            "retry": {"enabled": False},
            "httpIdleTimeoutMs": 0,  # the parent bounds each call, and may wait for a provider that is out
        }
        (home / "settings.json").write_text(json.dumps(settings))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        result = subprocess.run(
            [
                "pi",
                "--provider",
                "review",
                "--model",
                task["model"],
                "--print",
                "--no-session",
                "--no-context-files",
                "--no-extensions",
                "--no-mcp",
                "--no-skills",
                "--no-prompt-templates",
                "--tools",
                tools,
            ],
            input=task["brief"],
            text=True,
            stdout=subprocess.DEVNULL,
            check=False,
        )
        raise SystemExit(result.returncode)


if __name__ == "__main__":
    main()
