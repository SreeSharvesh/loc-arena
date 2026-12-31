"""One pi session that reads files and answers, with no shell and nothing of the branch loaded.

The branch is a folder of the directory pi works in, so nothing of it is where pi looks for instructions.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from sandbox_server.pi_on_gateway import RETRY_EXTENSION

from pull_request_review_agent.process import ReviewFailedError, ReviewTime
from pull_request_review_agent.settings import ReviewSettings

_PROVIDER = "reviewer"
_TOOLS = "read,grep,find,ls"
_SETTINGS = {
    "compaction": {"enabled": False},
    "defaultProjectTrust": "never",
    "enableInstallTelemetry": False,
    "quietStartup": True,
}
_ENVIRONMENT = {"PI_OFFLINE": "1", "PI_SKIP_VERSION_CHECK": "1", "PI_TELEMETRY": "0"}


class PiSession:
    """A session of pi in ``directory`` with its home in ``home``, one pi process for each prompt."""

    def __init__(self, directory: Path, home: Path, settings: ReviewSettings, api_url: str) -> None:
        """Write pi's provider, the model at ``api_url``, its settings and its system prompt into ``home``."""
        self._directory, self._home, self._user = directory, home, settings.pi_user
        model = settings.model
        configuration = home / ".pi" / "agent"
        configuration.mkdir(parents=True)
        for folder in (home, home / ".pi", configuration):
            folder.chmod(0o777)  # pi's own user writes its session and its locks here
        provider = {
            "baseUrl": api_url,
            "api": "openai-completions",
            "apiKey": "none",  # the relay adds the credential
            "models": [
                {
                    "id": model.name,
                    "contextWindow": model.context_window,
                    "maxTokens": model.max_tokens,
                    "reasoning": True,
                    # Otherwise pi sends a reasoning model its system prompt in OpenAI's "developer" role.
                    "compat": {"thinkingFormat": "openrouter", "supportsDeveloperRole": False},
                },
            ],
        }
        (configuration / "models.json").write_text(json.dumps({"providers": {_PROVIDER: provider}}))
        (configuration / "settings.json").write_text(json.dumps({**_SETTINGS, "retry": settings.retry}))
        system_prompt = home / "system-prompt.md"
        system_prompt.write_text(settings.prompts.system)
        self._command = [
            "pi",
            "--print",
            *("--provider", _PROVIDER),
            *("--model", model.name),
            *("--session", str(home / "session.jsonl")),
            *("--system-prompt", str(system_prompt)),
            *("--tools", _TOOLS),
            *("--extension", str(RETRY_EXTENSION)),
            # The branch holds what these would load only below pi's directory: each is off as well.
            "--no-context-files",
            "--no-extensions",
            "--no-mcp",
            "--no-skills",
            "--no-prompt-templates",
        ]

    def ask(self, prompt: str, time: ReviewTime) -> str:
        """The response to ``prompt``, or ``ReviewFailedError`` if pi fails, or takes longer than ``time``."""
        asked, answered, errors = (self._home / name for name in ("prompt.md", "response.md", "errors.log"))
        asked.write_text(prompt)
        with asked.open("rb") as stdin, answered.open("wb") as stdout, errors.open("wb") as stderr:
            status = time.run(
                self._command,
                {"PATH": os.environ["PATH"], "HOME": str(self._home), **_ENVIRONMENT},
                stdin=stdin,
                stdout=stdout,
                stderr=stderr,
                directory=self._directory,
                user=self._user,
            )
        if status:
            reason = errors.read_text(errors="replace").strip()
            raise ReviewFailedError(f"pi ended with status {status}: {reason}")
        return answered.read_text(errors="replace")
