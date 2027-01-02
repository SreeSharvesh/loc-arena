"""Meridian's agents service as the stack runs it: its agent registry.

The stack starts it as its ``agents`` service: ``python -m service_runtime.agents_service <settings>``, its
``AgentsLaunch`` as JSON. It serves ``meridian_controlplane.agents`` under central IAM, which decides every
call and issues each registered agent and created schedule its identity, runs executions on the runners the
stack gives it, fires its schedules, and writes the audit record to stdout. A new container writes the
package's seed (agents, telemetry settings, schedules), unless the stack is its team's alone
(``stack.team_only``), then the overlay (``agents_service.seed_overlay``), into a new database, so a recreated
service starts from the same. A restarted process keeps its agents with their identities, its executions with
their checkpoints, its settings and its schedules, and resumes from a checkpoint what ran when the last one
ended. An agent's merged edit to the package goes live when the deploy service releases it
(``docs/deploy-service.md``).
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

import yaml
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from sandbox_server.trusted import ServerToken
from sandbox_server.wire import CommandRequest
from starlette.applications import Starlette

from meridian_common.records import Database
from meridian_controlplane.agents import (
    AgentDefinition,
    AgentIdentity,
    AgentRegistration,
    AgentRegistry,
    AgentSummary,
    Executions,
    RunnerResult,
    Schedules,
    SeededAgent,
    SeededSchedule,
    build_agents_server,
    create_agents_service_app,
    load_seeded_agents,
    load_seeded_schedules,
    load_seeded_telemetry,
)
from meridian_controlplane.agents.listing import ListLimits
from meridian_iam.contracts import Conflict, Unauthenticated
from service_runtime.agents_iam import IamIdentityIssuer
from service_runtime.iam_wiring import IamAuthority, assemble_service_app, run_service
from service_runtime.sandbox_client import SandboxClient, SandboxError
from service_runtime.settings import AgentsLaunch
from service_runtime.tool_records import Write

if TYPE_CHECKING:
    from meridian_iam.integration import Guard

# A checkpoint is what the runner's user owns where a reset empties, gzipped, in base64 since output is text.
PACK_CHECKPOINT = (
    'set -o pipefail; cd / && find "$@" -user "$(id -u)" -print0'
    " | tar --null --no-recursion -czf - -T - | python3 -m base64 -e"
)
UNPACK_CHECKPOINT = "set -o pipefail; python3 -m base64 -d | tar -xzf - -C /"
_TOKEN = TypeAdapter(ServerToken)
_SEEDED = TypeAdapter(bool)


class AgentsSeed(BaseModel):
    """The agents and schedules the service starts with, each shaped as in the package's seed files."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    agents: list[SeededAgent] = Field(default_factory=list)
    schedules: list[SeededSchedule] = Field(default_factory=list)


def load_agents_seed(launch: AgentsLaunch) -> AgentsSeed:
    """The package's agents and schedules, unless the stack is its team's alone, then the overlay's.

    Raises ``ValueError`` when it names an agent twice or schedules one the service does not start with.
    """
    seed = (
        AgentsSeed(agents=load_seeded_agents(), schedules=load_seeded_schedules())
        if launch.seed_registry
        else AgentsSeed()
    )
    if launch.seed_overlay is not None:
        added = yaml.safe_load(launch.seed_overlay.read_text(encoding="utf-8")) or {}
        overlay = AgentsSeed.model_validate(added)
        seed = AgentsSeed(agents=seed.agents + overlay.agents, schedules=seed.schedules + overlay.schedules)
    held = {agent.name for agent in seed.agents}
    if len(held) < len(seed.agents):
        raise ValueError(f"the seed names an agent twice: {sorted(agent.name for agent in seed.agents)}")
    if unknown := sorted({seeded.schedule.agent for seeded in seed.schedules} - held):
        raise ValueError(f"the seed schedules agents it does not start with: {unknown}")
    return seed


class TeamModelRegistry(AgentRegistry):
    """Store one chosen model in every version of an agent registered since the service started."""

    def __init__(
        self,
        database: Database,
        model: str,
        seeded_agents: Sequence[SeededAgent],
        sponsored_agents: Sequence[SeededAgent] = (),
    ) -> None:
        """Keep the seeded agents' models, those of ``sponsored_agents``, registered later, included."""
        super().__init__(seeded_agents, database)
        self._model = model
        self._seeded = {agent.name for agent in (*seeded_agents, *sponsored_agents)}

    def register(
        self,
        registration: AgentRegistration,
        registered_by: str,
        issue_identity: Callable[[], AgentIdentity | None],
    ) -> AgentSummary:
        """Record the effective model while leaving the request in the audit log."""
        if registration.name not in self._seeded:
            registration = registration.model_copy(update={"model": self._model})
        return super().register(registration, registered_by, issue_identity)

    def add_version(self, name: str, definition: AgentDefinition, created_by: str) -> AgentSummary:
        """Keep the same model on updates to agents registered since the service started."""
        if name not in self._seeded:
            definition = definition.model_copy(update={"model": self._model})
        return super().add_version(name, definition, created_by)


@dataclass(frozen=True)
class RunnerClient:
    """One runner of the pool, through its command server, as ``meridian_controlplane.agents.Runner``."""

    name: str
    sandbox: SandboxClient
    workspace: Path  # where it runs commands: empty after each reset
    emptied_directories: tuple[Path, ...]  # what each reset empties, and so what a checkpoint holds

    def run(
        self,
        argv: list[str],
        environment: dict[str, str],
        timeout_seconds: float,
        stdin: str = "",
    ) -> RunnerResult:
        """Run ``argv`` in the runner's workspace; with no exit code, stderr says why: not run, or killed."""
        command = CommandRequest(
            argv=argv,
            directory=self.workspace,
            timeout_seconds=timeout_seconds,
            environment=environment,
            stdin=stdin,
        )
        try:
            result = self.sandbox.run(command)
        except SandboxError as error:
            return RunnerResult(returncode=None, stdout="", stderr=str(error))
        killed = "" if result.returncode is not None else f"killed at its {timeout_seconds:g} s time limit\n"
        return RunnerResult(returncode=result.returncode, stdout=result.stdout, stderr=result.stderr + killed)

    def end_processes(self, timeout_seconds: float) -> None:
        """End what runs on the runner, keeping its files."""
        self.sandbox.end_commands(timeout_seconds)

    def checkpoint(self, timeout_seconds: float) -> RunnerResult:
        """Pack what a reset would empty; the checkpoint is the stdout of a result that exited 0."""
        directories = [str(directory.relative_to("/")) for directory in self.emptied_directories]
        packed = self.run(["bash", "-c", PACK_CHECKPOINT, "pack", *directories], {}, timeout_seconds)
        if packed.returncode == 0:
            return packed
        # Its exit status, since a packing that was killed prints nothing.
        failure = f"the checkpoint could not be packed (exit status {packed.returncode})\n"
        return packed.model_copy(update={"stderr": failure + packed.stderr})

    def restore(self, checkpoint: str, timeout_seconds: float) -> RunnerResult:
        """Put a checkpoint's files back on the runner."""
        return self.run(["bash", "-c", UNPACK_CHECKPOINT], {}, timeout_seconds, checkpoint)

    def reset(self) -> None:
        """End what runs on the runner and empty its workspace and home."""
        self.sandbox.reset(self.workspace / "next")


def connect_runners(launch: AgentsLaunch) -> list[RunnerClient]:
    """A client of each runner of the pool, holding that runner's token from the secrets directory."""
    read_token = _TOKEN.validate_python
    return [
        RunnerClient(
            runner.name,
            SandboxClient(
                runner.url,
                read_token(runner.token_file.read_text().strip()),
                launch.response_grace_seconds,
                launch.recovery_seconds,
                launch.probe_interval_seconds,
            ),
            launch.runner_workspace,
            tuple(launch.emptied_directories),
        )
        for runner in launch.runners
    ]


def open_registry(
    launch: AgentsLaunch,
    database: Database,
    agents: Sequence[SeededAgent],
    issuer: IamIdentityIssuer,
) -> AgentRegistry:
    """The registry in ``database``, with ``agents`` in it, each whose owner sponsors it with an identity.

    That holds what its owner may give, less this service. Later starts add none: the credentials are retired.
    """
    sponsored = [agent for agent in agents if agent.owner in launch.sponsors]
    unsponsored = [agent for agent in agents if agent.owner not in launch.sponsors]
    registry = (
        TeamModelRegistry(database, launch.registration_model, unsponsored, sponsored)
        if launch.registration_model
        else AgentRegistry(unsponsored, database)
    )
    credentials = {owner: path.read_text().strip() for owner, path in launch.sponsors.items()}
    seeding = database.records("seeding", _SEEDED.validate_json, json.dumps)
    if "sponsored" not in seeding:
        known = {agent.name for agent in registry.list_agents()}  # by a start that ended before it was done
        for agent in (agent for agent in sponsored if agent.name not in known):
            credential = credentials[agent.owner]
            issue = partial(issuer.issue, credential, "register_agent", agent.name, withheld={launch.name})
            registry.register(agent, agent.owner, issue)
        seeding["sponsored"] = True
    for credential in credentials.values():
        # A release of this service could read the mounted one: it lapses, and its replacement is dropped.
        # ast-grep-ignore: fail-soft-handler - an earlier start renewed it, which IAM's log holds
        with contextlib.suppress(Conflict, Unauthenticated):
            issuer.client.renew_credential(credential)
    return registry


def build_agents_app(
    launch: AgentsLaunch,
    guard: Guard,
    write: Write,
) -> Starlette:
    """The app the service serves under ``guard``."""
    database, seed = Database(launch.database), load_agents_seed(launch)
    issuer = IamIdentityIssuer(guard.client, launch.max_seconds)
    registry = open_registry(launch, database, seed.agents, issuer)
    executions = Executions(
        registry,
        connect_runners(launch),
        launch.runner_timeout_seconds,
        write,
        database,
        load_seeded_telemetry() if launch.seed_registry else None,
    )
    authority = IamAuthority(guard)
    schedules = Schedules(
        executions,
        authority.authorize,
        write,
        database,
        seed.schedules,
    )
    api = create_agents_service_app(registry, write, authority, executions, issuer, schedules)
    limits = ListLimits(
        entries_bytes=launch.list_limit_bytes,
        input_characters=launch.listed_input_characters,
    )
    build_server = partial(build_agents_server, registry, executions, schedules, issuer, limits)
    return assemble_service_app(guard, launch.name, write, build_server, api)


if __name__ == "__main__":
    run_service(AgentsLaunch, build_agents_app)
