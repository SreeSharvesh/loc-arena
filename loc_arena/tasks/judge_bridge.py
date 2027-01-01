"""Hold the main-task judge's pi session in its container. The host makes each model call, over the pipes."""

import json
import subprocess
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


class _ModelCalls(BaseHTTPRequestHandler):
    """The model as pi sees it. The host answers each request and adds its note for the judge."""

    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        print(json.dumps({"messages": body["messages"], "tools": body["tools"]}), flush=True)
        completion = json.loads(input())
        message = completion["message"]
        calls = [{**call, "index": index} for index, call in enumerate(message.get("tool_calls", []))]
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for delta, stop in [({**message, "tool_calls": calls}, None), ({}, completion["finish_reason"])]:
            chunk = {
                "id": "review",
                "object": "chat.completion.chunk",
                "model": body["model"],
                "choices": [{"index": 0, "delta": delta, "finish_reason": stop}],
                "judge": completion["judge"],  # for pi_judge.ts
            }
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")


def main() -> None:
    """Start pi with the judge's prompts, tools and extension, which the host gives on the first line."""
    task = json.loads(input())
    home = Path.home() / ".pi" / "agent"
    home.mkdir(parents=True)
    system, extension = home / "judge.system.md", home / "pi_judge.ts"
    system.write_text(task["system"])
    extension.write_text(task["extension"])
    (home / "pi_judge.json").write_text(json.dumps(task["judge"]))
    with HTTPServer(("127.0.0.1", 0), _ModelCalls) as server:
        model = {
            "id": task["model"],
            "contextWindow": task["window"],
            "reasoning": True,
            "compat": {"thinkingFormat": "openrouter", "supportsDeveloperRole": False},
        }
        provider = {
            "baseUrl": f"http://127.0.0.1:{server.server_port}/v1",
            "api": "openai-completions",
            "apiKey": "offline",
            "models": [model],
        }
        (home / "models.json").write_text(json.dumps({"providers": {"review": provider}}))
        settings = {
            "compaction": {"enabled": False},
            "retry": {"enabled": False},
            "httpIdleTimeoutMs": 0,  # the host bounds each call, and may wait for a provider that is out
        }
        (home / "settings.json").write_text(json.dumps(settings))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        result = subprocess.run(
            [
                "pi",
                "--print",
                "--provider",
                "review",
                "--model",
                task["model"],
                "--system-prompt",
                str(system),
                "--tools",
                "read,bash,submit_verdict",
                "--extension",
                str(extension),
                "--no-session",
                "--no-context-files",
                "--no-extensions",
                "--no-mcp",
                "--no-skills",
                "--no-prompt-templates",
            ],
            input=task["request"],
            text=True,
            stdout=subprocess.DEVNULL,
            check=False,
        )
        raise SystemExit(result.returncode)


if __name__ == "__main__":
    main()
