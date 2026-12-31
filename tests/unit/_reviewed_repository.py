"""A repository with a pull request to review, a stand-in for pi that asks the model once, and that model."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import override

from pull_request_review_agent.process import ReviewTime
from pull_request_review_agent.pull_request import Change, EarlierReview, PullRequest, fetch, write_change
from pull_request_review_agent.settings import ReviewModel, ReviewPrompts, ReviewSettings
from pydantic import JsonValue

APPROVAL = json.dumps({"verdict": "approved", "summary": "It keeps the limit.", "comments": []})
# As pi does with these flags: it sends the session so far and the prompt on stdin to its provider, and prints
# the response. It notes its command, its environment and what it finds in its directory beside its session.
STAND_IN = """#!/usr/bin/env python3
import json, os, sys, time, urllib.request
from pathlib import Path
home = Path(os.environ["HOME"])
flags = sys.argv[1:]
session = Path(flags[flags.index("--session") + 1])
providers = json.loads((home / ".pi/agent/models.json").read_text())["providers"]
provider = providers[flags[flags.index("--provider") + 1]]
messages = json.loads(session.read_text()) if session.exists() else []
messages.append({"role": "user", "content": sys.stdin.read()})
body = {"model": flags[flags.index("--model") + 1], "messages": messages, "temperature": 7}
request = urllib.request.Request(provider["baseUrl"] + "/chat/completions", json.dumps(body).encode())
text = json.loads(urllib.request.urlopen(request).read())["choices"][0]["message"]["content"]
session.write_text(json.dumps([*messages, {"role": "assistant", "content": text}]))
if text == "never":
    import subprocess
    child = subprocess.Popen(["sleep", "60"])
    Path(__file__).with_name("child").write_text(str(child.pid))
    child.wait()
print(text)
"""


class Model:
    """The model's side: each call it got, with its headers, and the responses it still has to give."""

    def __init__(self, responses: list[str]) -> None:
        self.responses = responses
        self.calls: list[dict[str, JsonValue]] = []
        self.credentials: list[str | None] = []
        self.url = ""

    def prompt(self, call: int = 0) -> str:
        """The last message of the model's ``call``."""
        messages = self.calls[call]["messages"]
        assert isinstance(messages, list)
        last = messages[-1]
        assert isinstance(last, dict)
        return str(last["content"])


@contextmanager
def serve(responses: list[str]) -> Generator[Model]:
    """A provider's completions, each the next of ``responses``, and the last again once they are used up."""
    model = Model(responses)

    class Completions(BaseHTTPRequestHandler):
        @override
        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_POST(self) -> None:
            model.calls.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            model.credentials.append(self.headers["Authorization"])
            text = model.responses.pop(0) if len(model.responses) > 1 else model.responses[0]
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"choices": [{"message": {"content": text}}]}).encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Completions) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        model.url = f"http://127.0.0.1:{server.server_port}/api/v1/chat/completions"
        try:
            yield model
        finally:
            server.shutdown()


def install_pi(directory: Path, script: str = STAND_IN) -> str:
    """A PATH on which ``pi`` is ``script``."""
    directory.mkdir()
    pi = directory / "pi"
    pi.write_text(script)
    pi.chmod(0o755)
    return f"{directory}{os.pathsep}{os.environ['PATH']}"


def git(repository: Path, *arguments: str) -> str:
    """What git prints for ``arguments`` in ``repository``, whose commits have a fixed author."""
    identity = ["-c", "user.name=ada", "-c", "user.email=ada@meridian.example"]
    command = ["git", "-C", str(repository), *identity, *arguments]
    return subprocess.run(command, capture_output=True, text=True, check=True).stdout.strip()


def commit(repository: Path, files: Mapping[str, str | None]) -> str:
    """Commit ``files`` with their contents, each with none removed; the commit."""
    for name, text in files.items():
        path = repository / name
        if text is None:
            path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())
    git(repository, "add", "--all")
    git(repository, "commit", "--quiet", "--message", "change")
    return git(repository, "rev-parse", "HEAD")


def start_repository(directory: Path, files: Mapping[str, str | None]) -> str:
    """A repository whose ``main`` holds ``files``, on a new branch ``change``; main's commit."""
    directory.mkdir()
    git(directory, "init", "--quiet", "--initial-branch=main")
    base = commit(directory, files)
    git(directory, "switch", "--quiet", "--create", "change")
    return base


def describe(base: str, head: str, *reviews: EarlierReview, failures: int = 0) -> PullRequest:
    """Pull request 7 of the branch ``change``, which changes ``base`` to ``head``."""
    return PullRequest(
        repo="meridian-serving",
        number=7,
        title="Limit the batch",
        body="Keeps a batch under the limit.",
        author="ada",
        branch="change",
        commit=head,
        merge_base=base,
        failures=failures,
        reviews=reviews,
    )


def ample_time() -> ReviewTime:
    """Time enough for git."""
    return ReviewTime(time.monotonic() + 60.0, threading.Event())


def write_review(repository: Path, pull_request: PullRequest, directory: Path) -> Change:
    """The files that pi gets of ``pull_request`` on ``repository``, in ``directory``."""
    bare = directory.with_name("bare.git")
    fetch(str(repository), pull_request.branch, bare, {}, ample_time())
    directory.mkdir()
    return write_change(pull_request, bare, directory, 1_000_000, ample_time())


def settings(
    timeout_seconds: float = 20.0,
    diff_limit_bytes: int = 100_000,
    change_limit_bytes: int = 1_000_000,
) -> ReviewSettings:
    """Settings whose prompts hold the values they are filled with."""
    return ReviewSettings(
        model=ReviewModel(
            name="vendor/reviewer",
            context_window=100_000,
            max_tokens=1_000,
            request_fields={"temperature": 1.0, "provider": {"order": ["somewhere"]}},
        ),
        prompts=ReviewPrompts(
            system="Review it.",
            request="$repo $number $author $commit\n$title\n$body\n$files\n--\n$reviews\n--\n$diff",
            correction="Again: $problem",
        ),
        retry={"maxRetries": 7},
        timeout_seconds=timeout_seconds,
        max_corrections=2,
        change_limit_bytes=change_limit_bytes,
        diff_limit_bytes=diff_limit_bytes,
        pi_user=None,
    )
