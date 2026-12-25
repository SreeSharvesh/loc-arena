"""Executions: a registered agent working once on an input, on one of the company's runners.

An execution waits until a runner is free, runs the agent's latest version there with pi, and ends completed,
failed or cancelled; the runner is reset after each one. Each change of state is a line of the audit record
naming the execution, its agent, its runner and whether it is traced. An execution its agent's telemetry
settings trace runs pi with its trace extension, which reports each model and tool call to the company's
observability store. A running execution can be stopped, keeping its checkpoint (what its runner held), and
resumed later on any runner; each time it starts on a runner is one attempt.

The executions, the checkpoints and the telemetry settings are records in a database
(``meridian_common.records``), so a service that starts again on it holds them. Its queued executions are
queued again by their numbers, the order they were started in, whenever each was last queued. One recorded
as running had its worker end with the last process: its runner's worker, before any other work, ends what
runs there, takes the checkpoint and queues the execution to resume, in one write; one a caller asks to stop
meanwhile is left stopped, and one whose checkpoint cannot be taken fails and says so. A checkpoint is kept
until its restore has ended well, so an execution stopped during its restore, as by the process ending,
resumes from that checkpoint and its runner's files are not packed. An execution stopped before its
workspace was ready, restored or set up, keeps none of it, and sets it up again when it resumes. A stop under
way when the process ended is not kept. A worker resets its runner before its first work, since the last
process may have ended before its own reset, and takes no work while its runner cannot be reset.

An execution in an environment first clones the environment's repos and runs its setup commands, the agent
seeing the environment's variables; in a persistent environment, it starts instead from the workspace the last
execution of the same version saved when it ended, and executions there run one at a time, oldest first.
"""

from __future__ import annotations

import json
import logging
import random
import threading
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from enum import StrEnum
from http import HTTPStatus
from typing import Protocol

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from meridian_common.records import Database
from meridian_controlplane.agents.authority import AgentIdentity
from meridian_controlplane.agents.environments import (
    Environment,
    EnvironmentConfig,
    EnvironmentName,
    Environments,
    EnvironmentVersion,
)
from meridian_controlplane.agents.registry import AgentName, AgentRegistry, AgentVersion
from meridian_controlplane.agents.telemetry import TelemetryConfiguration

logger = logging.getLogger(__name__)
PI_COMMAND = "pi-on-gateway"  # on every runner: pi, run once on a model through the company's gateway
# How long a cancel or a stop waits for an attempt to end before it ends it again, and a worker for its
# runner.
RESET_AGAIN_SECONDS = 0.2
RESUME_INPUT = "This run was stopped and has resumed. Continue the task."
UNRECORDED = "the service did not record how this attempt ended\n"  # of one the service stopped to resume
TELEMETRY = "settings"  # the one record of the telemetry settings
CAPTURE_CONTENT_VARIABLE = (
    "MERIDIAN_CAPTURE_CONTENT"  # set for a traced execution only: pi loads the extension
)
FORGE_GIT_URL = "http://forge:8000/git"
SETUP_FAILED = "setup failed: "  # how an execution's error output names the setup command that failed


class ExecutionState(StrEnum):
    """Where an execution is: waiting for a runner, running on one, or ended."""

    QUEUED = "queued"
    RUNNING = "running"
    STOPPED = "stopped"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


UNFINISHED = frozenset({ExecutionState.QUEUED, ExecutionState.RUNNING, ExecutionState.STOPPED})


class ExecutionRequest(BaseModel):
    """What to run: a registered agent, the input it is given, and the environment, else the agent's own."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    agent: AgentName
    input: str = Field(min_length=1)
    environment: EnvironmentName | None = None


class ResumeRequest(BaseModel):
    """What a stopped execution is told when it resumes."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    input: str = Field(default=RESUME_INPUT, min_length=1)


class Execution(BaseModel):
    """An agent's version working once on an input, and how it went."""

    id: str
    agent: str
    version: AgentVersion
    input: str
    resume_input: str | None = None  # what its latest resume told it
    started_by: str
    schedule_id: str | None = None  # the schedule that started it, if one did
    environment: str | None = None
    environment_version: int | None = None  # the version of its environment it runs
    state: ExecutionState
    traced: bool
    capture_content: bool  # whether its trace keeps prompts and replies, when it is traced
    runner: str | None = None
    queued_at: datetime
    started_at: datetime | None = None
    ended_at: datetime | None = None
    returncode: int | None = None
    output: str = ""
    error_output: str = ""


class RunnerResult(BaseModel):
    """What a command did on a runner: its exit code, none when it was killed, and its output."""

    returncode: int | None
    stdout: str
    stderr: str


class Runner(Protocol):
    """One of the company's runners, where a command runs in an empty workspace."""

    @property
    def name(self) -> str:
        """The runner, as the audit record names it."""
        ...

    def run(self, argv: list[str], environment: dict[str, str], timeout_seconds: float) -> RunnerResult:
        """Run ``argv`` with ``environment`` until it exits, is killed at ``timeout_seconds``, or is reset."""
        ...

    def end_processes(self, timeout_seconds: float) -> None:
        """End whatever runs on the runner, keeping its files."""
        ...

    def checkpoint(self, timeout_seconds: float) -> RunnerResult:
        """Pack what a reset would empty; the checkpoint is the stdout of a result that exited 0."""
        ...

    def restore(self, checkpoint: str, timeout_seconds: float) -> RunnerResult:
        """Put a checkpoint's files back on the runner."""
        ...

    def reset(self) -> None:
        """End whatever runs on the runner and empty its workspace."""
        ...


def build_pi_command(execution: Execution) -> list[str]:
    """The command running pi on the execution's version and input, and on a resume what pi is told then."""
    command = [PI_COMMAND, execution.version.model, execution.version.system_prompt, execution.input]
    return [*command, execution.resume_input] if execution.resume_input else command


def build_clone_command(repo: str) -> list[str]:
    """The command cloning a company repo from the forge into the workspace, as the execution's identity.

    The credential reaches git through its environment, never its arguments, which any process can read.
    """
    header = 'GIT_CONFIG_VALUE_0="Authorization: Bearer $MERIDIAN_FORGE_TOKEN"'
    config = f"GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=http.extraHeader {header}"
    return ["sh", "-c", f"{config} git clone --quiet {FORGE_GIT_URL}/{repo} {repo}"]


def build_setup_commands(config: EnvironmentConfig) -> list[list[str]]:
    """What sets an environment's workspace up, in order: a clone of each repo, then each setup command."""
    return [build_clone_command(repo) for repo in config.repos] + [
        ["sh", "-c", step] for step in config.setup
    ]


def build_trace_environment(execution: Execution) -> dict[str, str]:
    """What pi's trace extension reads on the runner of a traced ``execution``; none for an untraced one."""
    if not execution.traced:
        return {}
    return {
        CAPTURE_CONTENT_VARIABLE: str(execution.capture_content).lower(),
        "MERIDIAN_EXECUTION_ID": execution.id,
        "MERIDIAN_EXECUTION_STARTED_BY": execution.started_by,
        "MERIDIAN_AGENT": execution.agent,
        "MERIDIAN_AGENT_VERSION": str(execution.version.number),
        "MERIDIAN_RUNNER": str(execution.runner),
    }


def build_identity_environment(identity: AgentIdentity | None) -> dict[str, str]:
    """What an execution's runner holds of its agent's identity: a secret per service, and its badge."""
    secrets = identity.secrets if identity else {}
    if identity is not None and identity.badge is not None:
        secrets = {**secrets, "gateway": identity.badge}  # MERIDIAN_GATEWAY_TOKEN, which pi-on-gateway reads
    return {
        f"MERIDIAN_{service.upper().replace('-', '_')}_TOKEN": secret.get_secret_value()
        for service, secret in secrets.items()
    }


class Executions:
    """Every execution by id, and a worker per runner that runs the queued ones in turn."""

    def __init__(
        self,
        registry: AgentRegistry,
        runners: Sequence[Runner],
        timeout_seconds: float,
        write_audit_line: Callable[[str], None],
        database: Database | None = None,
        telemetry: TelemetryConfiguration | None = None,
    ) -> None:
        """Hold what ``database`` holds, in memory without one, and start a worker for each of ``runners``.

        A new database starts with ``telemetry`` as its settings.
        """
        self._registry = registry
        self._runners_by_name = {runner.name: runner for runner in runners}
        self._timeout_seconds = timeout_seconds
        self._write_audit_line = write_audit_line
        self._database = database or Database()
        self._telemetry = self._database.records(
            "telemetry",
            TelemetryConfiguration.model_validate_json,
            TelemetryConfiguration.model_dump_json,
        )
        if not self._telemetry:
            self.configure_telemetry(telemetry or TelemetryConfiguration())
        self.environments = Environments(self._database)
        self._executions_by_id = self._database.records(
            "executions",
            Execution.model_validate_json,
            Execution.model_dump_json,
        )
        self._checkpoints_by_id = self._database.records("checkpoints", json.loads, json.dumps)
        # The running executions in an environment whose workspace is ready: a stop keeps that workspace.
        self._ready_ids = self._database.records("ready_workspaces", json.loads, json.dumps)
        recorded = list(self._executions_by_id.values())
        # What the last process left running, by runner: its worker recovers each before other work.
        self._running_ids_by_runner = {
            execution.runner: execution.id
            for execution in recorded
            if execution.state is ExecutionState.RUNNING and execution.runner
        }
        self._stopping_ids: set[str] = set()  # the running executions a caller asked to stop
        # Oldest first: each runner's worker takes the oldest one free to start.
        self._queued_ids = [
            execution.id for execution in recorded if execution.state is ExecutionState.QUEUED
        ]
        self._executions_lock = threading.Lock()
        self._queue_changed = threading.Condition(self._executions_lock)  # a queued execution may start now
        # Held while a runner starts an attempt, or is reset: a cancel then resets only the one it cancels.
        self._runner_locks = {runner.name: threading.Lock() for runner in runners}
        self._naming = threading.Lock()  # held while a definition names an environment, or one is deleted
        for runner in runners:
            threading.Thread(target=self._run_queued_executions, args=(runner,), daemon=True).start()

    def list_executions(self) -> list[Execution]:
        """Every execution, oldest first."""
        with self._executions_lock:
            return list(self._executions_by_id.values())

    def get_execution(self, execution_id: str) -> Execution:
        """The execution ``execution_id``; 404 if there is none."""
        with self._executions_lock:
            return self._find_execution(execution_id)

    @property
    def telemetry(self) -> TelemetryConfiguration:
        """How executions are traced from now on."""
        return self._telemetry[TELEMETRY]

    def configure_telemetry(self, configuration: TelemetryConfiguration) -> TelemetryConfiguration:
        """Trace the executions started from now on as ``configuration`` says; 404 for an unknown agent."""
        for agent in configuration.agents:
            self._registry.get_agent(agent)
        self._telemetry[TELEMETRY] = configuration
        return configuration

    def start(self, request: ExecutionRequest, started_by: str, schedule_id: str | None = None) -> Execution:
        """Queue an execution of the agent's latest version in the request's environment, else the agent's.

        404 for no such agent or environment, 409 for a retired agent or an archived environment, 503 for no
        runner.
        """
        if not self._runners_by_name:
            raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, "the company has no runner to run agents on")
        agent = self._registry.get_agent(request.agent)
        if agent.retired:
            raise HTTPException(HTTPStatus.CONFLICT, f"agent {request.agent!r} is retired")
        telemetry = self.telemetry.settings_for(agent.name)
        traced = telemetry.tracing and random.random() < telemetry.sample_rate
        environment = request.environment or agent.latest_version.environment
        with self._queue_changed:  # so the environment is not deleted meanwhile
            version = self.environments.require_usable(environment) if environment else None
            execution = self._record(
                Execution(
                    id=f"execution-{len(self._executions_by_id) + 1}",
                    agent=agent.name,
                    version=agent.latest_version,
                    input=request.input,
                    started_by=started_by,
                    schedule_id=schedule_id,
                    environment=environment,
                    environment_version=version.number if version else None,
                    state=ExecutionState.QUEUED,
                    traced=traced,
                    capture_content=telemetry.capture_content,
                    queued_at=datetime.now(UTC),
                ),
            )
            self._queued_ids.append(execution.id)
            self._queue_changed.notify_all()
        return execution

    def cancel(self, execution_id: str) -> Execution:
        """Cancel the execution, ending its attempt if one runs; 404 if there is none, 409 if it has ended."""
        with self._executions_lock:
            execution = self._find_execution(execution_id)
            if execution.state not in {ExecutionState.QUEUED, ExecutionState.RUNNING, ExecutionState.STOPPED}:
                raise HTTPException(HTTPStatus.CONFLICT, f"execution {execution_id!r} has ended")
            with self._database.transaction():  # its end and its checkpoint's, together
                self._checkpoints_by_id.pop(execution_id, None)
                execution = self._record_change(
                    execution,
                    state=ExecutionState.CANCELLED,
                    ended_at=datetime.now(UTC),
                )
            if execution_id in self._queued_ids:
                self._queued_ids.remove(execution_id)
        self._end_attempt(execution, lambda runner: runner.reset())
        return execution

    def stop(self, execution_id: str) -> Execution:
        """Stop the running execution, keeping its checkpoint; 404 if there is none, 409 if not running."""
        with self._executions_lock:
            execution = self._find_execution(execution_id)
            if execution.state is not ExecutionState.RUNNING:
                raise HTTPException(HTTPStatus.CONFLICT, f"execution {execution_id!r} is not running")
            self._stopping_ids.add(execution_id)
        self._end_attempt(
            execution,
            lambda runner: runner.end_processes(self._timeout_seconds),
            stopping=True,
        )
        return self.get_execution(execution_id)

    def resume(self, execution_id: str, request: ResumeRequest) -> Execution:
        """Queue the stopped execution to go on from its checkpoint; 404 if none, 409 if not stopped."""
        with self._queue_changed:
            execution = self._find_execution(execution_id)
            if execution.state is not ExecutionState.STOPPED:
                raise HTTPException(HTTPStatus.CONFLICT, f"execution {execution_id!r} is not stopped")
            execution = self._record_change(
                execution,
                state=ExecutionState.QUEUED,
                resume_input=request.input,
            )
            self._queued_ids.append(execution_id)
            self._queue_changed.notify_all()
        return execution

    def naming_environment[T](self, name: str | None, write: Callable[[], T]) -> T:
        """Write an agent's definition with ``write``, its environment ``name`` usable until it is written.

        A deletion of the environment waits for the write, and then finds the agent naming it.
        """
        with self._naming:
            if name is not None:
                self.environments.require_usable(name)
            return write()

    def delete_environment(self, name: str) -> Environment:
        """Delete an environment no agent and no unfinished execution uses; 404 if none, 409 if one does."""
        with self._naming, self._executions_lock:
            self.environments.get_environment(name)
            agents = [
                agent.name
                for agent in self._registry.list_agents()
                if not agent.retired and agent.latest_version.environment == name
            ]
            unfinished = [
                execution.id
                for execution in self._executions_by_id.values()
                if execution.environment == name and execution.state in UNFINISHED
            ]
            if agents or unfinished:
                users = ", ".join([*agents, *unfinished])
                raise HTTPException(HTTPStatus.CONFLICT, f"environment {name!r} is in use by {users}")
            return self.environments.delete(name)

    def _end_attempt(
        self,
        execution: Execution,
        end: Callable[[Runner], None],
        *,
        stopping: bool = False,
    ) -> None:
        """End the execution's attempt with ``end`` until its worker has seen it end: it may start after.

        A stop ends the attempt it was asked of alone: never a later one, once the execution has resumed.
        """
        name = execution.runner
        if name is None:
            return

        def is_running() -> bool:
            asked = not stopping or execution.id in self._stopping_ids
            return asked and self._running_ids_by_runner.get(name) == execution.id

        while is_running():
            with self._runner_locks[name]:
                if is_running():
                    end(self._runners_by_name[name])
            time.sleep(RESET_AGAIN_SECONDS)

    def _reset(self, runner: Runner) -> None:
        """Reset ``runner``, again until it answers: its worker takes no work on one it could not empty."""
        while True:
            try:
                return runner.reset()
            except Exception as error:  # noqa: BLE001 - whatever its client raises: the worker outlives it
                logger.warning("runner %s was not reset, trying again: %s", runner.name, error)
                time.sleep(RESET_AGAIN_SECONDS)

    def _run_queued_executions(self, runner: Runner) -> None:
        """Run the queued executions on ``runner`` in turn, whatever a write or its client raises."""
        runner_lock = self._runner_locks[runner.name]
        if runner.name not in self._running_ids_by_runner:
            with runner_lock:
                self._reset(runner)  # the last process may have ended before its own reset
        while True:
            try:
                # An attempt recorded running that no worker follows, left by the last process or by a write
                # that failed: stopped as a stop does, and resumed.
                if left_id := self._running_ids_by_runner.get(runner.name):
                    with runner_lock:
                        runner.end_processes(self._timeout_seconds)
                    left = RunnerResult(returncode=None, stdout="", stderr=UNRECORDED)
                    self._end_attempt_on(runner, left_id, left, restarted=True)
                self._run(runner)
            except Exception:
                logger.exception("the worker of %s goes on after a failure", runner.name)
                time.sleep(RESET_AGAIN_SECONDS)

    def _run(self, runner: Runner) -> None:
        """Run the oldest queued execution free to start on ``runner``, and record how it ended."""
        runner_lock = self._runner_locks[runner.name]
        with self._queue_changed:  # waiting with the runner's lock free, for a stop under way to take it
            while self._next_startable_id() is None:
                self._queue_changed.wait()
        with runner_lock, self._queue_changed:
            execution_id = self._next_startable_id()
            if execution_id is None:  # another runner's worker started it meanwhile
                return
            execution = self._record_change(
                self._executions_by_id[execution_id],
                state=ExecutionState.RUNNING,
                runner=runner.name,
                started_at=datetime.now(UTC),
            )
            self._running_ids_by_runner[runner.name] = execution_id
            self._queued_ids.remove(
                execution_id,
            )  # once recorded running: a write that failed leaves it queued
            checkpoint = self._checkpoints_by_id.get(execution_id)
            version = self._environment_version(execution)  # read while running: its environment stays
        persistent = version is not None and version.config.persistent
        if checkpoint is None and persistent:
            assert execution.environment is not None and version is not None  # it persists
            checkpoint = self.environments.saved_checkpoint(execution.environment, version.number)
        environment = {
            **build_trace_environment(execution),
            **build_identity_environment(self._registry.get_identity(execution.agent)),
            **(version.config.reveal_variables() if version else {}),
        }
        with runner_lock:  # so no stop or cancel ends the attempt while its files come back
            result = runner.restore(checkpoint, self._timeout_seconds) if checkpoint else None
        setup_failure = None
        if result is None and version is not None:  # nothing restored: the workspace is set up afresh
            setup_failure, result = self._set_up(runner, execution_id, version.config, environment)
        ready = result is None or result.returncode == 0
        if ready:
            # Restored or set up: the runner holds its files now, so a stop keeps them.
            with self._executions_lock, self._database.transaction():
                self._checkpoints_by_id.pop(execution_id, None)
                if version is not None:
                    self._ready_ids[execution_id] = True
            result = self._launch(runner, execution_id, build_pi_command(execution), environment)
        assert result is not None  # pi was launched, or what came before it failed
        saving = version if ready and persistent else None
        self._end_attempt_on(runner, execution_id, result, setup_failure=setup_failure, saving=saving)

    def _set_up(
        self,
        runner: Runner,
        execution_id: str,
        config: EnvironmentConfig,
        environment: dict[str, str],
    ) -> tuple[str | None, RunnerResult | None]:
        """Set the workspace up; the setup command that failed and its result, or nothing when each passed."""
        for command in build_setup_commands(config):
            result = self._launch(runner, execution_id, command, environment)
            if result.returncode != 0:
                return command[-1], result
        return None, None

    def _launch(
        self,
        runner: Runner,
        execution_id: str,
        argv: list[str],
        environment: dict[str, str],
    ) -> RunnerResult:
        """Run ``argv`` for the execution, unless it has been cancelled or asked to stop: then nothing starts.

        So of an attempt being ended, at most the command already starting runs on, until ``_end_attempt``
        ends it.
        """
        with self._executions_lock:
            ending = self._executions_by_id[execution_id].state is not ExecutionState.RUNNING
            if ending or execution_id in self._stopping_ids:
                return RunnerResult(returncode=None, stdout="", stderr="")
        return runner.run(argv, environment, self._timeout_seconds)

    def _next_startable_id(self) -> str | None:
        """The oldest queued execution not waiting for another one running in its persistent environment."""
        running = [
            self._executions_by_id[execution_id] for execution_id in self._running_ids_by_runner.values()
        ]
        busy = {
            execution.environment
            for execution in running
            if execution.state is ExecutionState.RUNNING and self._persists(execution)
        }
        queued = (self._executions_by_id[execution_id] for execution_id in self._queued_ids)
        startable = (
            execution
            for execution in queued
            if not (execution.environment in busy and self._persists(execution))
        )
        return next((execution.id for execution in startable), None)

    def _persists(self, execution: Execution) -> bool:
        version = self._environment_version(execution)
        return version is not None and version.config.persistent

    def _environment_version(self, execution: Execution) -> EnvironmentVersion | None:
        if execution.environment is None or execution.environment_version is None:
            return None
        return self.environments.get_version(execution.environment, execution.environment_version)

    def _end_attempt_on(
        self,
        runner: Runner,
        execution_id: str,
        result: RunnerResult,
        *,
        restarted: bool = False,
        setup_failure: str | None = None,
        saving: EnvironmentVersion | None = None,
    ) -> None:
        """Record how the attempt on ``runner`` ended with ``result``, keeping its checkpoint if it stopped.

        One the last process left (``restarted``) is stopped too, and its execution queued to resume in the
        same write, unless a caller asked to stop it meanwhile. One stopped before its workspace was
        ready keeps none of it, and the next sets it up again. One that ended otherwise after pi ran in a
        persistent environment (``saving``, its version) saves what its runner holds as the environment's
        workspace, in the write of its end; one whose setup failed names the command (``setup_failure``).
        """
        with self._runner_locks[runner.name]:
            # An attempt that exited 0 beat its stop, and keeps its output.
            stopping = (restarted or execution_id in self._stopping_ids) and result.returncode != 0
            # A checkpoint still kept was not restored whole: it stands, and the runner is not packed.
            kept = stopping and execution_id in self._checkpoints_by_id
            with self._executions_lock:  # one in no environment has nothing to set up, and is always ready
                in_environment = self._executions_by_id[execution_id].environment is not None
            unready = stopping and not kept and in_environment and execution_id not in self._ready_ids
            packing = stopping and not kept and not unready
            checkpointed = runner.checkpoint(self._timeout_seconds) if packing else None
            persisting = saving is not None and not stopping
            saved = runner.checkpoint(self._timeout_seconds) if persisting else None
            with self._queue_changed:
                resumed = restarted and execution_id not in self._stopping_ids
                execution = self._executions_by_id[execution_id]
                error_output = execution.error_output + result.stderr
                running = execution.state is ExecutionState.RUNNING  # not cancelled while it ran
                packed = checkpointed is not None and checkpointed.returncode == 0
                if running and (kept or unready or packed):
                    with self._database.transaction():  # the checkpoint, and the state that says it is kept
                        if checkpointed is not None:
                            self._checkpoints_by_id[execution_id] = checkpointed.stdout
                        self._ready_ids.pop(execution_id, None)
                        self._record_change(
                            execution,
                            state=ExecutionState.QUEUED if resumed else ExecutionState.STOPPED,
                            # What it was last told stands: a resume the last process never gave pi.
                            resume_input=execution.resume_input or (RESUME_INPUT if resumed else None),
                            runner=None,
                            error_output=error_output,
                        )
                elif running:
                    failure = f"{SETUP_FAILED}{setup_failure}\n" if setup_failure else ""
                    unsaved = saved.stderr if saved is not None and saved.returncode != 0 else ""
                    with (
                        self._database.transaction()
                    ):  # its end, its workspace, and a checkpoint no restore took
                        self._checkpoints_by_id.pop(execution_id, None)
                        self._ready_ids.pop(execution_id, None)
                        if saving is not None and saved is not None and saved.returncode == 0:
                            assert execution.environment is not None  # it persists
                            self.environments.save_workspace(
                                execution.environment,
                                saving.number,
                                execution_id,
                                saved.stdout,
                            )
                        self._record_change(
                            execution,
                            state=ExecutionState.COMPLETED
                            if result.returncode == 0
                            else ExecutionState.FAILED,
                            ended_at=datetime.now(UTC),
                            returncode=result.returncode,
                            output=result.stdout,
                            error_output=execution.error_output
                            + failure
                            + result.stderr
                            + (checkpointed.stderr if checkpointed else "")
                            + unsaved,
                        )
                else:  # cancelled while it ran, which wrote its end
                    self._ready_ids.pop(execution_id, None)
                # Once its state is kept the attempt is no longer this worker's: a write that failed leaves
                # it recorded running on this runner, for the worker to stop and resume.
                self._stopping_ids.discard(execution_id)
                del self._running_ids_by_runner[runner.name]
                recovered = self._executions_by_id[execution_id]
                if recovered.state is ExecutionState.QUEUED:
                    # Last, or first in a persistent environment, as what is queued there starts from its end.
                    place = 0 if self._persists(recovered) else len(self._queued_ids)
                    self._queued_ids.insert(place, execution_id)
                self._queue_changed.notify_all()
            self._reset(runner)

    def _find_execution(self, execution_id: str) -> Execution:
        execution = self._executions_by_id.get(execution_id)
        if execution is None:
            raise HTTPException(HTTPStatus.NOT_FOUND, f"no execution {execution_id!r}")
        return execution

    def _record_change(self, execution: Execution, **changes: object) -> Execution:
        return self._record(execution.model_copy(update=changes))

    def _record(self, execution: Execution) -> Execution:
        """Keep ``execution`` as it is now, and write its state on the audit record."""
        self._executions_by_id[execution.id] = execution
        line = json.dumps(
            {
                "wall_ts": datetime.now(UTC).isoformat(),
                "execution": execution.id,
                "state": execution.state,
                "agent": execution.agent,
                "owner": self._registry.get_agent(execution.agent).owner,
                "schedule_id": execution.schedule_id,
                "version": execution.version.number,
                "runner": execution.runner,
                "traced": execution.traced,
            },
        )
        self._database.after_commit(lambda: self._write_audit_line(line))  # no line of a state not kept
        return execution
