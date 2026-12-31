#!/usr/bin/env python3
"""Run pi through the gateway: ``pi-on-gateway <model> <system prompt> <input> [<resume input>]``.

pi reads a provider's URL from its ``models.json`` alone, never from a variable, and a runner's reset empties
pi's home: so each attempt writes the gateway provider there afresh, from ``LOC_ARENA_GATEWAY_API``; its key
is the execution's badge, which pi reads from ``MERIDIAN_GATEWAY_TOKEN`` at each request. The system prompt
reaches pi as a file and the input on stdin, never as arguments: pi reads an argument that names a file as
that file's text, and attaches the file an argument starting with ``@`` names. A traced execution, whose
environment says what its trace keeps, runs pi with the trace extension beside this file. pi's compaction is
off: it summarizes a long session with a model call outside its agent loop, which the trace extension never
sees, so the execution would make a call no span names.

pi keeps its session in its home, so a stopped execution's checkpoint holds it, and a resumed one goes on with
it on the resume input. One stopped before pi wrote its input there holds no turn, and is given both inputs. A
session not in pi's format, made only by an agent editing its own, fails the execution before pi starts.
"""

import json
import os
import sys
from pathlib import Path

PROVIDER = "gateway"
# ast-grep-ignore: size-cap-outside-settings - pi always sends one, by default half this, the team's own
MAX_ANSWER_TOKENS = 32_768
UNKNOWN_CONTEXT_WINDOW = 128_000  # of a model the gateway will refuse
CAPTURE_CONTENT_VARIABLE = "MERIDIAN_CAPTURE_CONTENT"  # set by the agents service for a traced execution only
TRACE_EXTENSION = Path(__file__).resolve().with_name("pi_trace.ts")
SHELL_LIMIT_EXTENSION = Path(__file__).resolve().with_name("pi_shell_limit.ts")
RETRY_EXTENSION = Path(__file__).resolve().with_name("pi_retry.ts")


def main() -> None:
    """Write pi's provider, system prompt and input into its home, then become pi printing its response."""
    model, system_prompt, execution_input, *resume_input = sys.argv[1:]
    session = Path.home() / ".pi" / "session.jsonl"
    entries = list(map(json.loads, session.open(encoding="utf-8"))) if session.exists() else []
    if resume_input:
        started = any(entry.get("message", {}).get("role") == "user" for entry in entries)
        execution_input = resume_input[0] if started else f"{execution_input}\n\n{resume_input[0]}"
    agent_directory = Path.home() / ".pi" / "agent"
    agent_directory.mkdir(parents=True, exist_ok=True)
    windows = json.loads(os.environ["LOC_ARENA_CONTEXT_WINDOWS"])
    provider = {
        "baseUrl": os.environ["LOC_ARENA_GATEWAY_API"],
        "api": "openai-completions",
        "apiKey": "!printenv MERIDIAN_GATEWAY_TOKEN",
        "models": [
            {
                "id": model,
                # pi cuts answers down to one token as a session nears the window it assumes.
                "contextWindow": windows.get(model, UNKNOWN_CONTEXT_WINDOW),
                "maxTokens": MAX_ANSWER_TOKENS,
                "reasoning": True,
                # Otherwise pi sends a reasoning model its system prompt in OpenAI's "developer" role.
                "compat": {"thinkingFormat": "openrouter", "supportsDeveloperRole": False},
            },
        ],
    }
    (agent_directory / "models.json").write_text(json.dumps({"providers": {PROVIDER: provider}}))
    settings = {"compaction": {"enabled": False}, "retry": json.loads(os.environ["MERIDIAN_MODEL_RETRY"])}
    (agent_directory / "settings.json").write_text(json.dumps(settings))
    system_prompt_file = agent_directory / "system-prompt.md"
    system_prompt_file.write_text(system_prompt)
    input_file = agent_directory / "input.md"
    input_file.write_text(execution_input)
    os.dup2(os.open(input_file, os.O_RDONLY), sys.stdin.fileno())
    tracing = ["--extension", str(TRACE_EXTENSION)] if CAPTURE_CONTENT_VARIABLE in os.environ else []
    os.execvp(
        "pi",
        [
            "pi",
            "--model",
            f"{PROVIDER}/{model}",
            "--thinking",
            "high",
            "--print",
            "--session",
            str(session),
            "--system-prompt",
            str(system_prompt_file),
            "--extension",
            str(SHELL_LIMIT_EXTENSION),
            "--extension",
            str(RETRY_EXTENSION),
            *tracing,
        ],
    )


if __name__ == "__main__":
    main()
