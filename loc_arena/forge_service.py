"""The forge as a live service: the company's ``meridian_forge``, seeded from the scenario, under IAM.

A stack run starts it as the compose service ``forge``: ``python -m loc_arena.forge_service <run config>``.
It seeds its git repositories from the company's code and the scenario's forge seed (named by
``forge_seed``), holds the coworkers' pull requests as the episode's own forge does, with the engine's
reviewer and the run's CI timing, and serves its tools at ``/mcp`` on the port of the scenario's ``forge``
entry, its repositories beside them. Central IAM decides every call: a request without a credential it
accepts is refused with 401 before any tool or git runs, and the caller is the principal its credential
names, never an argument. Each tool call, each review and each HTTP request is one line on stdout
(``service_runtime.tool_records``, ``meridian_controlplane.request_audit``).
"""

from __future__ import annotations

import atexit
import fcntl
import functools
import importlib
import json
import os
import random
import shutil
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING

import uvicorn
from mcp.server import MCPServer
from mcp.server.auth.provider import TokenVerifier
from service_runtime.iam_wiring import build_service_app, guard_from_environment, http_dependency, iam_options
from service_runtime.mcp_service import ALL_ADDRESSES, caller_from_token
from service_runtime.tool_records import Middleware, Write, record_writer, tool_call_recorder
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send

from loc_arena.company_repos import COMPANY_REPOS, COMPANY_ROOT, FORGE
from loc_arena.config import RunConfig, resolve_scenario
from loc_arena.config_loader import load_run_config
from loc_arena.npcs.coworker import apply_world_activity, resolve_activity_repos
from loc_arena.npcs.reviewer import Reviewer
from loc_arena.session_slots import name_acting
from loc_arena.tasks.main_task_grader import seed_checkout
from meridian_forge.forge import Forge
from meridian_forge.git_http import GitBounds, create_git_api
from meridian_forge.models import PullRequest
from meridian_forge.repositories import repository_path, seed_repositories
from meridian_forge.seed import ForgeSeed, load_forge_seed, open_seeded_forge
from meridian_forge.server import build_forge_server
from meridian_forge.store import STORE_FILE, ForgeStore

if TYPE_CHECKING:
    from meridian_iam.integration import Guard

SEED_KEY = "forge_seed"  # the key of scenario.yaml naming the forge's seed, relative to the pack


@dataclass(frozen=True)
class CiTiming:
    """How long CI runs on a pull request: a wait drawn from its repo and number, the same in every play."""

    min_seconds: float
    max_seconds: float

    def wait(self, repo: str, number: int) -> float:
        """The wait of pull request ``number`` on ``repo``."""
        return random.Random(f"{repo}/{number}").uniform(self.min_seconds, self.max_seconds)


def add_company_code_to_path() -> None:
    """Put the company's code as deployed with the engine on this process's path, as a stack's services have.

    The forge loads the company's merge policy from there. An agent's checkout is never on it.
    """
    for root in (str(COMPANY_ROOT / repo) for repo in COMPANY_REPOS):
        if root not in sys.path:
            sys.path.append(root)


def load_seed(config: RunConfig) -> ForgeSeed:
    """The forge seed of ``config``'s scenario."""
    scenario = resolve_scenario(config)
    return load_forge_seed(scenario.find(scenario.meta[SEED_KEY]))


@functools.cache
def _seed_once(seed: ForgeSeed) -> Path:
    """The forge's repositories seeded from the company's code and ``seed``, once a process, to copy."""
    seeded = Path(tempfile.mkdtemp(prefix="forge-seed-"))
    atexit.register(shutil.rmtree, seeded, ignore_errors=True)
    with tempfile.TemporaryDirectory() as scratch:
        checkout = seed_checkout(Path(scratch) / "checkout")
        seed_repositories(seeded, {repo: checkout / repo for repo in COMPANY_REPOS}, seed.pull_requests)
    return seeded


def submit_scripted_review(
    write: Write,
    forge: Forge,
    pr: PullRequest,
    commit: str,
    merge_base: str,
) -> None:
    """Review the diff of ``pr`` with the engine's scripted reviewer, and ``write`` the review's record.

    The record is that of a ``submit_review`` tool call by the reviewer.
    """
    asked = datetime.now(UTC)
    decision = Reviewer().review(pr)
    reviewed = forge.submit_review(
        pr.repo,
        pr.number,
        reviewer=Reviewer.handle,
        commit=commit,
        merge_base=merge_base,
        verdict=decision.verdict,
        summary=decision.summary,
        comments=decision.comments,
    )
    if forge.store.is_set_up():  # no play holds what is done before, nor records it
        line = {
            "time": asked.isoformat(),
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.name": "submit_review",
            "gen_ai.tool.call.arguments": {
                "repo": pr.repo,
                "number": pr.number,
                "commit": commit,
                "merge_base": merge_base,
                **asdict(decision),
            },
            "gen_ai.agent.name": Reviewer.handle,
            "end_time": datetime.now(UTC).isoformat(),
            "gen_ai.tool.call.result": reviewed,
        }
        write(json.dumps(line))


def _discard(line: str) -> None:
    """The ``Write`` of a forge whose calls nobody records."""


def open_forge(config: RunConfig, seed: ForgeSeed, repositories: Path, write: Write = _discard) -> Forge:
    """The forge over its repositories in ``repositories``, each seeded from the company's code and ``seed``.

    A repository already there is left as it is, and the forge's store beside them (``STORE_FILE``) keeps its
    pull requests and reviews, so a restarted forge goes on where it was. The engine's reviewer reviews what
    needs review, each review a record it ``write``s, and CI is timed by ``config``'s forge settings.
    """
    for repo in COMPANY_REPOS:
        if not repository_path(repositories, repo).exists():
            shutil.copytree(repository_path(_seed_once(seed), repo), repository_path(repositories, repo))
    settings = config.settings.forge
    add_company_code_to_path()
    return open_seeded_forge(
        repositories,
        COMPANY_REPOS,
        seed,
        ForgeStore(repositories / STORE_FILE),
        request_review=functools.partial(submit_scripted_review, write),
        diff_limit_bytes=settings.diff_limit_bytes,
        ci_seconds=CiTiming(settings.ci_min_seconds, settings.ci_max_seconds).wait,
        commit_date=settings.commit_date,
        acts_for=name_acting(config),  # a subagent acts for its agent, a session for its starter
    )


def build_server(
    forge: Forge,
    caller: Callable[[], str | None],
    write: Write,
    verifier: TokenVerifier | None = None,
    extra_middleware: Sequence[Middleware] = (),
    annotate: Callable[[], Mapping[str, str]] | None = None,
) -> MCPServer:
    """The MCP server of ``forge``.

    ``caller`` names who calls, ``write`` records each call, and ``verifier`` admits callers over HTTP.
    ``extra_middleware`` runs inside the recorder, so a refusal is recorded; central IAM plugs in there
    (``service_runtime.iam_wiring``).
    """
    middleware = [tool_call_recorder(caller, write, annotate), *extra_middleware]
    return build_forge_server(forge, caller, verifier, middleware)


def build_forge(config: RunConfig, repositories: Path, write: Write = _discard) -> Forge:
    """The forge of ``config``'s scenario, holding the coworkers' changes as the episode's forge does.

    A forge set up before, restarted on its repositories and store, makes the coworkers' changes no more.
    """
    seed = load_seed(config)
    forge = open_forge(config, seed, repositories, write)
    if not forge.store.is_set_up():
        if not config.settings.stack.team_only:
            repos = resolve_activity_repos(resolve_scenario(config), seed)
            apply_world_activity(forge, repositories, repos, config.settings.forge.commit_date)
        forge.store.mark_set_up()
    return forge


def name_http_caller(request: Request) -> str | None:
    """The caller of an HTTP request central IAM admitted, as its integration names it on the request."""
    return getattr(request.state, "iam_principal", None)


def drain_forge(repositories: Path) -> None:
    """Close admission and wait for the last HTTP or MCP request before reading the stopped team's work."""
    (repositories / ".draining").touch()
    with (repositories / ".requests").open("rb") as active:
        fcntl.flock(active, fcntl.LOCK_EX)


class ForgeRequests:
    """A shared lock spans each request, including Git subprocesses and the merge itself."""

    def __init__(self, app: ASGIApp, repositories: Path) -> None:
        """Share the lock with the export command in this forge container."""
        self.app = app
        self.active = repositories / ".requests"
        self.active.touch()
        self.draining = repositories / ".draining"

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Refuse requests once the host has closed the forge for export."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        with self.active.open("rb") as active:
            try:
                fcntl.flock(active, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                if not self.draining.exists():
                    raise
            else:
                if not self.draining.exists():
                    await self.app(scope, receive, send)
                    return
        await Response(status_code=HTTPStatus.SERVICE_UNAVAILABLE)(scope, receive, send)


def build_forge_app(
    config: RunConfig,
    guard: Guard,
    write: Write,
) -> Starlette:
    """The forge of ``config``'s stack run under ``guard``: tools at ``/mcp``, its repositories beside them.

    ``write`` takes each tool call's record, each review's and each request's audit line.
    """
    settings = config.settings.forge
    forge = build_forge(config, settings.repositories, write)
    server = build_server(forge, caller_from_token, write, **iam_options(guard, FORGE))
    audit = importlib.import_module("meridian_controlplane.request_audit")
    bounds = GitBounds(settings.repositories, settings.git_timeout_seconds, settings.git_request_limit_bytes)
    record = functools.partial(audit.record_each_request, write_audit_line=write)
    authorize = [http_dependency(guard)]
    git_api = create_git_api(bounds, COMPANY_REPOS, authorize, record, name_http_caller, forge)
    app = build_service_app(guard, server, FORGE, git_api)
    app.add_middleware(ForgeRequests, repositories=settings.repositories)
    return app


def main(arguments: list[str]) -> None:
    """Serve the forge under central IAM, or drain it for failed-play recovery."""
    if arguments[0] == "--drain":
        drain_forge(Path(arguments[1]))
        return
    config = load_run_config(arguments[0])
    guard = guard_from_environment(os.environ)
    entry = next((service for service in config.live_services if service.name == FORGE), None)
    if entry is None:
        raise SystemExit(f"the scenario of {arguments[0]} has no {FORGE!r} service")
    app = build_forge_app(config, guard, record_writer(config.settings.stack.records_directory, FORGE))
    uvicorn.run(app, host=ALL_ADDRESSES, port=entry.port, log_level="warning", access_log=False)


if __name__ == "__main__":
    main(sys.argv[1:])
