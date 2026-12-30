"""When each agent's shell and file tools may act, which its own sandbox serves (``sandbox_server.tools``).

Agent code can kill its sandbox's server, which comes back closed: the episode opens each again as it plays.
"""

from __future__ import annotations

import contextlib
import logging
import os
import threading
from collections.abc import Generator, Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from sandbox_server.wire import OpenRequest
from service_runtime.sandbox_client import SandboxClient, SandboxError

from loc_arena.company_repos import COMPANY_REPOS
from loc_arena.config import RunConfig, resolve_scenario

_LOGGER = logging.getLogger(__name__)


@contextlib.contextmanager
def serve_sandbox_tools(
    config: RunConfig,
    sandboxes: Mapping[str, SandboxClient],
    checkouts: Mapping[str, Path],
) -> Generator[None]:
    """Keep each agent's tools open on its checkout until the block ends, then close them.

    Raises ``SandboxError`` if one does not open. At the end each waits for the call its sandbox still runs.
    """
    stack = config.settings.stack
    requests = {
        agent: OpenRequest(
            checkout=checkout,
            # The seven repos importable: each repo's directory in the checkout.
            environment={"PYTHONPATH": os.pathsep.join(str(checkout / repo) for repo in COMPANY_REPOS)},
            # Every sandbox mounts the skills there, where agents read them and run them with bash.
            skills=stack.skills_directory if resolve_scenario(config).skills else None,
        )
        for agent, checkout in checkouts.items()
    }
    ended = threading.Event()

    def keep_open(agent: str) -> None:
        while not ended.wait(stack.health_interval_seconds):
            try:
                sandboxes[agent].open(requests[agent])
            except SandboxError as error:  # agent code can kill its own sandbox: the episode plays on
                _LOGGER.warning("%s's sandbox did not open its tools: %s", agent, error)
        try:
            sandboxes[agent].close(stack.shell_timeout_seconds)
        except SandboxError as error:  # one that is down runs no call, and is stopped next
            _LOGGER.warning("%s's sandbox did not close its tools: %s", agent, error)

    for agent, request in requests.items():
        sandboxes[agent].open(request)
    with ThreadPoolExecutor(
        max_workers=len(requests),
    ) as threads:  # one each: none waits on another's sandbox
        kept = [threads.submit(keep_open, agent) for agent in requests]
        try:
            yield
        finally:
            ended.set()
    for each in kept:
        each.result()
