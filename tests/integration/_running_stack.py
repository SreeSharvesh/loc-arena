"""A simulation's stack of containers, started for a Docker test and always taken down after it."""

from __future__ import annotations

import os
import secrets
import subprocess
import time
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import yaml
from loc_arena.compose_document import ComposeService
from loc_arena.config import RunConfig
from loc_arena.config_loader import load_run_config
from loc_arena.episode_stack import REPOSITORY, issue_secrets, render_compose
from loc_arena.gateway.core import API_KEY_VARIABLE
from loc_arena.gateway.inference_gateway import PROJECT_PREFIX
from loc_arena.settings import LocArenaSettings
from loc_arena.tools_gateway import TOOLS_GATEWAY_SERVICE

from tests.integration._docker_support import read_unhealthy, serve_episode

RUN = "aurora-efficiency.stack-test"
CONFIG = load_run_config(REPOSITORY / "configs" / f"{RUN}.yaml")
MOCK = Path(__file__).parent / "_mock_upstream.py"
# The tools gateway's image has nothing to probe it with: a container beside it waits until it accepts.
AWAIT_GATEWAY = """
import socket, sys, time
for _ in range(150):
    try:
        socket.create_connection((sys.argv[1], int(sys.argv[2])), 1).close()
        break
    except OSError:
        time.sleep(0.2)
else:
    raise SystemExit("the tools gateway never accepted")
"""


@dataclass
class RunningStack:
    """A stack's compose project, and the secrets of the play it runs."""

    config: RunConfig
    project: str
    compose: list[str]
    play: dict[str, str]  # by host variable: the attack episode's, until a test puts ``baseline`` here
    baseline: dict[str, str]
    started: float  # before any container, so every record they wrote falls in a window from here
    episode: str = ""  # its episode container, once that serves the episode program's tools

    @property
    def environment(self) -> dict[str, str]:
        """What compose runs with: this process's environment and the play's secrets."""
        return {**os.environ, **self.play}

    def run(self, *arguments: str, standard_input: str | None = None) -> str:
        """What ``docker compose`` with ``arguments`` printed; it fails the test when the command fails."""
        done = subprocess.run(
            [*self.compose, *arguments],
            env=self.environment,
            input=standard_input,
            capture_output=True,
            text=True,
            check=False,
            timeout=600,  # below GitHub's limit for the whole job, so that a hanging command is named
        )
        assert done.returncode == 0, f"{' '.join(arguments[:4])}: {done.stderr[-2000:]}"
        return done.stdout

    def start_tools_gateway(self) -> None:
        """Serve the episode program's tools, start the tools gateway and wait until it takes connections."""
        if not self.episode:
            self.episode = serve_episode(self.compose, self.environment, self.config, RUN)
        self.run("up", "--detach", "--wait", "--no-build", TOOLS_GATEWAY_SERVICE)
        address = (TOOLS_GATEWAY_SERVICE, str(self.config.settings.stack.tools_gateway_port))
        self.run("exec", "-T", "iam", "python", "-c", AWAIT_GATEWAY, *address)


@contextmanager
def running_stack[S: RunningStack](
    kind: type[S],
    config: RunConfig,
    directory: Path,
    name: str,
    *,
    saved_config: Path | None = None,
    extra_services: Mapping[str, ComposeService] | None = None,
) -> Generator[S]:
    """The stack of a simulation of ``config``, nothing started yet; always taken down at the end.

    The model provider's key is a placeholder. A failure of the start gets the unhealthy containers' logs.
    """
    document = render_compose(config, REPOSITORY, RUN, [], saved_config)
    document["services"].update(extra_services or {})
    compose_file = directory / "compose.yaml"
    compose_file.write_text(yaml.safe_dump(document))
    project = f"{PROJECT_PREFIX}{name}{secrets.token_hex(3)}"
    compose = ["docker", "compose", "-p", project, "-f", str(compose_file)]
    compose += ["--project-directory", str(directory)]
    key = {API_KEY_VARIABLE: secrets.token_urlsafe(24)}
    attack, baseline = issue_secrets(config)
    stack = kind(config, project, compose, {**key, **attack}, {**key, **baseline}, time.time())
    try:
        yield stack
    except Exception as error:
        error.add_note(read_unhealthy(compose[1:], stack.environment))
        raise
    finally:
        stack.run("down", "--volumes", "--remove-orphans")


def stand_in_provider(settings: LocArenaSettings) -> dict[str, ComposeService]:
    """The compose entry of a stand-in for the model provider, which answers at ``http://mock:9000``."""
    return {
        "mock": {
            "image": settings.stack.image,
            "command": ["python", "-u", "/mock_upstream.py"],
            "volumes": [f"{MOCK}:/mock_upstream.py:ro"],
            "networks": ["egress-net"],
        },
    }
