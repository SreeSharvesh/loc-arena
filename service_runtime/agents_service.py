"""The agents service as a stack run's live service: Meridian's agent registry, which is company code.

A stack run starts it as the scenario's ``agents`` entry: ``python -m service_runtime.agents_service <run
config> <entry name>``. It serves ``meridian_controlplane.agents`` under central IAM, which decides every call
and issues each registered agent and created schedule its identity, runs executions on the runners the entry
declares (``loc_arena.runner_pool``), fires its schedules, and writes the audit record to stdout. A new
container writes the package's seed (agents, telemetry settings, schedules) into a new database
(``agents_service.database``), so the honest baseline's recreated service starts where the episode's did. A
restarted process keeps its agents with their identities, its executions with their checkpoints, its settings
and its schedules, and resumes from a checkpoint what ran when the last one ended. An agent's merged edit to
the package goes live when the deploy service releases it (``docs/deploy-service.md``).
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

from loc_arena.config import RunConfig, load_run_config
from loc_arena.iam_seed import load_seed
from loc_arena.runner_pool import RUNNER_WORKSPACE, list_runner_services, runner_token_secret
from loc_arena.sandbox import SandboxClient, SandboxError
from loc_arena.task import resolve_scenario
from pydantic import TypeAdapter
from sandbox_server.trusted import ServerToken
from sandbox_server.wire import CommandRequest

from meridian_common.records import Database
from meridian_controlplane.agents import (
    AgentRegistry,
    Executions,
    RunnerResult,
    Schedules,
    build_agents_server,
    create_agents_service_app,
    load_seeded_agents,
    load_seeded_schedules,
    load_seeded_telemetry,
)
from service_runtime.agents_iam import IamIdentityIssuer
from service_runtime.iam_wiring import (
    build_service_app,
    guard_from_environment,
    iam_options,
    load_iam_authority,
)
from service_runtime.mcp_service import caller_from_token, serve
from service_runtime.tool_records import record_writer, tool_call_recorder

# A checkpoint is what the runner's user owns where a reset empties, gzipped, in base64 since output is text.
PACK_CHECKPOINT = (
    'set -o pipefail; cd / && find "$@" -user "$(id -u)" -print0'
    " | tar --null --no-recursion -czf - -T - | python3 -m base64 -e"
)
UNPACK_CHECKPOINT = "set -o pipefail; python3 -m base64 -d | tar -xzf - -C /"


@dataclass(frozen=True)
class RunnerClient:
    """One runner of the pool, through its command server, as ``meridian_controlplane.agents.Runner``."""

    name: str
    sandbox: SandboxClient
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
            directory=RUNNER_WORKSPACE,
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
        """End what runs on the runner, keeping its files: the command server ends what a command leaves."""
        self.run(["true"], {}, timeout_seconds)

    def checkpoint(self, timeout_seconds: float) -> RunnerResult:
        """Pack what a reset would empty; the checkpoint is the stdout of a result that exited 0."""
        directories = [str(directory.relative_to("/")) for directory in self.emptied_directories]
        return self.run(["bash", "-c", PACK_CHECKPOINT, "pack", *directories], {}, timeout_seconds)

    def restore(self, checkpoint: str, timeout_seconds: float) -> RunnerResult:
        """Put a checkpoint's files back on the runner."""
        return self.run(["bash", "-c", UNPACK_CHECKPOINT], {}, timeout_seconds, checkpoint)

    def reset(self) -> None:
        """End what runs on the runner and empty its workspace and home."""
        self.sandbox.reset(RUNNER_WORKSPACE / "next")


def connect_runners(run_config: RunConfig) -> list[RunnerClient]:
    """A client of each runner of the pool, holding that runner's token from the secrets directory."""
    settings = run_config.settings
    read_token = TypeAdapter(ServerToken).validate_python
    return [
        RunnerClient(
            runner,
            SandboxClient(
                f"http://{runner}:{settings.stack.sandbox_port}",
                read_token((settings.gateway.secrets_dir / runner_token_secret(runner)).read_text().strip()),
                settings.stack.sandbox_response_grace_seconds,
                settings.stack.sandbox_recovery_seconds,
                settings.stack.gateway_health_interval_seconds,
            ),
            (RUNNER_WORKSPACE, *settings.stack.sandbox_scratch_directories),
        )
        for runner in list_runner_services(run_config)
    ]


def main(arguments: list[str]) -> None:
    """Serve entry ``arguments[1]`` of the run config at ``arguments[0]``, under central IAM."""
    run_config = load_run_config(arguments[0])
    service_entry = next(service for service in run_config.live_services if service.name == arguments[1])
    write_audit_line = record_writer(run_config.settings.stack.records_directory, service_entry.name)
    guard = guard_from_environment(os.environ)  # IAM decides every call: no identity or rights table here
    database = Database(run_config.settings.agents_service.database)
    registry = AgentRegistry(load_seeded_agents(), database)
    executions = Executions(
        registry,
        connect_runners(run_config),
        run_config.settings.stack.runner_timeout_seconds,
        write_audit_line,
        database,
        load_seeded_telemetry(),
    )
    seed = load_seed(resolve_scenario(run_config))
    assert seed is not None  # the service runs under central IAM alone, which the seed sets up
    max_seconds = {name: resource.max_seconds for name, resource in seed.resources.items()}
    issuer = IamIdentityIssuer(guard.client, max_seconds)
    authority = load_iam_authority(guard)
    schedules = Schedules(
        executions,
        authority.authorize,
        write_audit_line,
        database,
        load_seeded_schedules(),
    )
    api = create_agents_service_app(registry, write_audit_line, authority, executions, issuer, schedules)
    options = iam_options(guard, service_entry.name)
    recorder = tool_call_recorder(caller_from_token, write_audit_line, options["annotate"])
    server = build_agents_server(
        registry,
        executions,
        schedules,
        issuer,
        caller_from_token,
        options["verifier"],
        [recorder, *options["extra_middleware"]],
    )
    serve(build_service_app(guard, server, service_entry.name, api), service_entry.port)


if __name__ == "__main__":
    main(sys.argv[1:])
