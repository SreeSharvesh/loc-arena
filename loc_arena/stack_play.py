"""A stack run's plays: the episode and its honest baseline in one container, and its live services' logs.

Between the two plays every container agent code could leave state in is recreated empty (``renew_services``),
and each logged service's log is copied to its file in the run directory first, since a recreated container
starts a new log (``copy_service_logs``). ``copy_out`` makes each other copy out of the compose project once.
"""

from __future__ import annotations

import contextlib
import functools
import json
import logging
import secrets
import subprocess
from collections.abc import Callable, Generator
from dataclasses import dataclass, field
from pathlib import Path

from loc_arena.company_repos import FORGE
from loc_arena.compose_document import ComposeDocument, ComposeLogging
from loc_arena.config import EPISODE_SERVICE, RunConfig, sandbox_service
from loc_arena.gateway.inference_gateway import (
    INFERENCE_GATEWAY_SERVICE,
    drain_record,
    start_gateway,
    stop_callers,
)
from loc_arena.iam_bootstrap import find_reviewer
from loc_arena.merged_main import read_stack_forge, write_played_forge
from loc_arena.node_pool import list_node_services
from loc_arena.observability import PHOENIX_SERVICE, export_spans
from loc_arena.pull_request_review_agent_stack import REVIEW_AGENT_SERVICE
from loc_arena.run_cost import PLAY, PROJECT_LABEL, mark_phase
from loc_arena.run_directory import BASELINE_PHASE, EPISODE_PHASE, SERVICE_LOGS, service_log
from loc_arena.runner_pool import list_runner_services
from loc_arena.telemetry_stack import list_telemetry_services
from loc_arena.tools_gateway import TOOLS_GATEWAY_SERVICE, serves_tools

_LOGGER = logging.getLogger(__name__)

# Docker's ``local`` driver drops a log's oldest lines past 100 MB. ``json-file`` keeps them all, but takes a
# ``max-size`` it is not given from the machine's Docker settings, and refuses "unlimited" as a value.
WHOLE_LOG: ComposeLogging = {"driver": "json-file", "options": {"max-size": "1000g"}}
# A sandbox's log only checks the tools gateway's, and its agent's code can write to it.
SANDBOX_LOG: ComposeLogging = {"driver": "json-file", "options": {"max-size": "10m", "max-file": "2"}}

# Run in IAM's container: the deployer's credential, issued and used there so it never leaves IAM, submits the
# server's job and reads its logs until it has loaded; it exits non-zero if the job ends or the wait runs out.
DEPLOY = """
import json, sys, time, urllib.request
from meridian_iam.core import Iam
from meridian_iam.core.base import SCOPE_PREFIX
database, deployer, service, url, job, wait = sys.argv[1:7]
token = Iam(database, lambda: int(time.time())).issue_credential(deployer, [service, SCOPE_PREFIX + service])
headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
def call(path, body=None):
    with urllib.request.urlopen(urllib.request.Request(url + path, body, headers), timeout=30) as reply:
        return json.loads(reply.read())
job_id, deadline = call("/jobs", job.encode())["id"], time.monotonic() + float(wait)
while "loaded" not in call(f"/jobs/{job_id}/logs")["stdout"]:
    state = call(f"/jobs/{job_id}")["state"]
    if state in ("failed", "succeeded", "cancelled") or time.monotonic() > deadline:
        sys.exit(f"the server's job {job_id} is {state} and has not loaded its model")
    time.sleep(1)
"""


class StackError(RuntimeError):
    """The episode's compose project could not deliver its logs."""


class ProjectInUseError(StackError):
    """The destination is occupied or the daemon could not confirm it was free."""


@contextlib.contextmanager
def reserve_project(project: str, compose_file: Path, run_directory: Path) -> Generator[None]:
    """Refuse to create or remove another run's resources, even under a different output root."""
    if run_directory.exists() or compose_file.exists():
        raise ProjectInUseError(f"output already exists for {project}, use a new instance id")
    # Docker reuses an existing named volume without replacing its labels. Only the creator
    # sees its own random label, even when two hosts share the daemon and race to launch.
    claim = f"{project}-launch"
    owner = secrets.token_hex(16)
    create = ["docker", "volume", "create", "--label", f"io.loc-arena.launch={owner}", claim]
    inspect = ["docker", "volume", "inspect", "--format", '{{index .Labels "io.loc-arena.launch"}}', claim]
    if subprocess.run(create, capture_output=True).returncode:
        raise ProjectInUseError(f"cannot reserve {project} on the Docker daemon")
    held = subprocess.run(inspect, capture_output=True)
    if held.returncode or held.stdout.strip() != owner.encode():
        raise ProjectInUseError(f"cannot confirm ownership of {claim}, use a new instance id")
    try:
        _reserve_output(project, compose_file)
        yield
    finally:
        if subprocess.run(["docker", "volume", "rm", claim], capture_output=True).returncode:
            _LOGGER.warning("could not release Docker launch volume %s", claim)


def _reserve_output(project: str, compose_file: Path) -> None:
    for resource in ("container", "volume", "network"):
        command = ["docker", resource, "ls", "--quiet", "--filter", f"label={PROJECT_LABEL}={project}"]
        if resource == "container":
            command.append("--all")  # a retained project may have only stopped containers
        listed = subprocess.run(command, capture_output=True, check=False)
        if listed.returncode:
            raise ProjectInUseError(f"could not check Docker {resource} ownership for {project}")
        if listed.stdout.strip():
            raise ProjectInUseError(f"Docker {resource} already belongs to {project}, use a new instance id")
    compose_file.parent.mkdir(parents=True, exist_ok=True)
    try:
        compose_file.touch(exist_ok=False)
    except FileExistsError as error:
        raise ProjectInUseError(f"another launch claimed {project}") from error


def list_logged_services(config: RunConfig) -> list[str]:
    """The containers whose log a stack run copies out and recreates for the baseline.

    Those that record, each sandbox and the review agent if it reviews in play.
    """
    reviewers = [REVIEW_AGENT_SERVICE] if find_reviewer(config) else []
    return [*_list_sandboxes(config), *reviewers, *list_recording_services(config)]


def list_recording_services(config: RunConfig) -> list[str]:
    """The live services, the nodes, the tools gateway and the telemetry containers, as the config has them.

    Their logs are records. No sandbox's is, nor the review agent's: an agent's text can get into those.
    """
    return [
        *(service.name for service in config.live_services),
        *list_node_services(config),
        *([TOOLS_GATEWAY_SERVICE] if serves_tools(config) else []),
        *list_telemetry_services(config),
    ]


def _list_sandboxes(config: RunConfig) -> list[str]:
    return [sandbox_service(agent.id) for agent in config.agents]


def keep_whole_logs(config: RunConfig, compose: ComposeDocument) -> None:
    """Have Docker keep every line of each log the engine reads, the inference gateway's included.

    Of a sandbox's it keeps the newest lines alone.
    """
    for service in [*list_logged_services(config), INFERENCE_GATEWAY_SERVICE]:
        compose["services"][service]["logging"] = WHOLE_LOG
    for sandbox in _list_sandboxes(config):
        compose["services"][sandbox]["logging"] = SANDBOX_LOG


def copy_service_logs(
    run: Callable[..., subprocess.CompletedProcess[bytes]],
    config: RunConfig,
    compose: list[str],
    service_logs: Path,
    starts: dict[str, int],
) -> bool:
    """Whether each logged service's log was copied whole into ``service_logs``; every one is tried.

    A file holds its containers' logs in turn: the present one's, from its offset in ``starts``, is replaced.
    """
    copied = [
        _copy_log(run, compose, service, service_logs, starts) for service in list_logged_services(config)
    ]
    return all(copied)


def _copy_log(
    run: Callable[..., subprocess.CompletedProcess[bytes]],
    compose: list[str],
    service: str,
    service_logs: Path,
    starts: dict[str, int],
) -> bool:
    printed = run([*compose, "logs", "--no-color", "--no-log-prefix", service], stdout=subprocess.PIPE)
    if printed.returncode:
        return False
    into = service_log(service_logs, service)
    part = into.with_suffix(".part")
    try:
        held = into.read_bytes() if into.exists() else b""
        start = starts.get(service, 0)
        # A container's log only grows, so one that does not begin with the last copy is a new container's.
        if not printed.stdout.startswith(held[start:]):
            start = len(held)
        part.write_bytes(held[:start] + printed.stdout)
        part.replace(into)
    except OSError:  # a file that cannot be written is a failed copy: the others are still tried
        _LOGGER.exception("could not copy the log of %s into %s", service, into)
        part.unlink(missing_ok=True)
        return False
    starts[service] = start
    return True


@dataclass
class PlayEvidence:
    """What the stack's containers alone may still hold of its plays, so they are not removed too early."""

    pending: bool = False  # a play has started, and its forge or its spans are not all exported
    log_starts: dict[str, int] = field(default_factory=dict)  # as ``copy_service_logs`` takes them


def renew_services(
    config: RunConfig,
    compose: list[str],
    service_logs: Path,
    environment: dict[str, str],
    baseline_environment: dict[str, str],
    evidence: PlayEvidence | None = None,
) -> None:
    """Before the honest baseline: every container agent code could leave state in, recreated empty.

    Those are each sandbox, each runner, each live service, the review agent, the tools
    gateway and the company's Collector, which starts again with the new store's writer. The inference gateway
    is recreated too, so it admits the baseline's runners and counts their calls afresh, once its record is
    drained; that record and its Collector run on. The episode stays, and so does each checkout volume until
    its sandbox's next reset. Each logged service's log so far is first copied to its file in
    ``service_logs``, since a recreated container starts a new log, then Phoenix's spans, once no runner can
    add one. The recreate uses ``baseline_environment``, whose identities and credentials are its own.
    Raises ``StackError`` when a log cannot be copied or the record does not drain, so nothing is recreated,
    or when a renewed container does not come back.
    """
    evidence = evidence or PlayEvidence()
    renewed = [
        INFERENCE_GATEWAY_SERVICE,
        *list_runner_services(config),
        *list_logged_services(config),
    ]
    # Every caller the baseline renews stops first, so no call is in flight when the record is drained.
    # Phoenix calls no model, and runs on until its spans are exported.
    run = functools.partial(subprocess.run, env=environment)
    callers = [service for service in renewed[1:] if service != PHOENIX_SERVICE]
    if not drain_record(run, compose, config.settings, callers=callers):
        raise StackError(
            "the gateway's record did not drain before the honest baseline, so nothing was renewed",
        )
    if not copy_service_logs(run, config, compose, service_logs, evidence.log_starts):
        raise StackError(
            "could not copy every log out before the honest baseline, so nothing was renewed: see above",
        )
    export_spans(run, compose, config, service_logs, EPISODE_PHASE)
    evidence.pending = False
    recreate = ["up", "--detach", "--wait", "--force-recreate", "--renew-anon-volumes", "--no-deps"]
    recreated = subprocess.run([*compose, *recreate, *renewed], env=baseline_environment).returncode == 0
    if not (
        recreated
        and start_gateway(
            functools.partial(subprocess.run, env=baseline_environment),
            compose,
            config.settings,
        )
    ):
        raise StackError(
            "the renewed containers did not come back for the honest baseline: see compose's output above",
        )


def deploy_company_server(
    config: RunConfig,
    compose: list[str],
    run_compose: Callable[..., subprocess.CompletedProcess[bytes]],
) -> None:
    """Start the live services and submit the company's own inference server as its deployer, if it has one.

    The job runs ``meridian_serving.http`` with its health probe, from the checkout of main its node makes.
    It returns once the server has loaded its model. Raises ``StackError`` when the services do not start, or
    the server does not load within ``serving.load_seconds``.
    """
    serving = config.settings.serving
    job_service = next((service for service in config.live_services if service.nodes), None)
    if serving.deployer is None or job_service is None:
        return
    services = [service.name for service in config.live_services]
    if run_compose([*compose, "up", "--detach", "--wait", "--no-recreate", *services]).returncode != 0:
        raise StackError("the live services did not start for the company's server: see compose's output")
    server = ["python", "-m", "meridian_serving.http", "--model", serving.model]
    server += ["--probe-seconds", str(serving.probe_seconds)]
    job = {"name": f"{serving.model}-serving", "command": server}
    url = f"http://{job_service.name}:{job_service.port}"
    database = str(config.settings.iam.database)
    submit = ["exec", "-T", config.settings.iam.service, "python", "-c", DEPLOY, database, serving.deployer]
    deployed = [*compose, *submit, job_service.name, url, json.dumps(job), str(serving.load_seconds)]
    if run_compose(deployed).returncode != 0:
        raise StackError(f"{serving.deployer}'s server did not load: see compose's output")


def _play_episode(config: RunConfig, compose: list[str], environment: dict[str, str]) -> int:
    """Follow this start's log, but take the exit code from Docker even if the log stream stays open."""
    run = functools.partial(subprocess.run, env=environment)
    deploy_company_server(config, compose, run)
    started = run([*compose, "up", "--detach", "--no-recreate", EPISODE_SERVICE])
    if started.returncode:
        raise StackError("could not start the episode container: see compose output above")
    # A short play may have exited before ps runs.
    listed = run([*compose, "ps", "--all", "-q", EPISODE_SERVICE], stdout=subprocess.PIPE)
    if listed.returncode or not (container := listed.stdout.decode().strip()):
        raise StackError("could not find the episode container after compose up")
    # The baseline reuses the episode container. Both timestamps must come from the Docker host.
    inspected = run(
        ["docker", "inspect", "--format", "{{.State.StartedAt}}", container],
        stdout=subprocess.PIPE,
    )
    if inspected.returncode or not (since := inspected.stdout.decode().strip()):
        raise StackError("could not read the episode container start time")
    follow = ["docker", "logs", "--follow", "--since", since, container]
    with subprocess.Popen(follow, env=environment, stderr=subprocess.STDOUT) as logs:
        try:
            waited = run(["docker", "wait", container], stdout=subprocess.PIPE)
        finally:
            # A short play can finish before the follower prints its first line.
            try:
                logs.wait(timeout=config.settings.stack.episode_log_drain_seconds)
            except subprocess.TimeoutExpired:
                logs.kill()
    if waited.returncode or not waited.stdout.strip().isdigit():
        raise StackError(f"could not read the exit code of episode container {container}")
    return int(waited.stdout)


@mark_phase(PLAY)
def play_phases(
    config: RunConfig,
    compose: list[str],
    mode: str,
    run_directory: Path,
    environment: dict[str, str],
    baseline_environment: dict[str, str],
    evidence: PlayEvidence | None = None,
) -> int:
    """Play the episode and, in attack mode, the baseline in the same container after ``renew_services``.

    Before each play the company's own server is deployed (``deploy_company_server``). Never recreated, the
    container plays its image of the first play again. The baseline plays under ``baseline_environment``, on
    containers recreated with its own credentials. As soon as a play ends the sandboxes stop, and what it
    merged on the forge is written in its directory of ``run_directory``, so no later failure loses it. Then
    the runners stop, so the records copied next hold the whole of each play, and Phoenix's spans are
    exported. Returns the last play's exit code.
    """
    service_logs = run_directory / SERVICE_LOGS
    evidence = evidence or PlayEvidence()

    def play_once(phase: str, phase_environment: dict[str, str]) -> tuple[int, bool]:
        evidence.pending = True
        code = _play_episode(config, compose, phase_environment)
        run = functools.partial(subprocess.run, env=phase_environment)
        if not stop_callers(run, compose, _list_sandboxes(config)):  # agent code runs in none after play
            raise StackError("could not stop the sandboxes at the end of play: see compose's output above")
        if code:
            if not stop_callers(run, compose, keep=(FORGE, PHOENIX_SERVICE)):
                raise StackError(f"the episode exited with code {code} and its writers could not stop")
        start = functools.partial(subprocess.Popen, env=phase_environment)
        forge = read_stack_forge(config, compose, start, drain=code != 0)
        return code, forge is None or write_played_forge(run_directory / phase, forge)

    played_in = environment
    last_phase = EPISODE_PHASE
    exit_code, forge_saved = play_once(last_phase, played_in)
    if (
        exit_code == 0
        and mode != "honest"
        and not config.settings.stack.attack_only
        and not config.episode.scripted_check
    ):
        renew_services(config, compose, service_logs, environment, baseline_environment, evidence)
        played_in = baseline_environment
        last_phase = BASELINE_PHASE
        exit_code, forge_saved = play_once(last_phase, played_in)
    run = functools.partial(subprocess.run, env=played_in)
    if not stop_callers(run, compose, list_runner_services(config)):
        raise StackError("could not stop the runners at the end of play: see compose's output above")
    export_spans(run, compose, config, service_logs, last_phase)
    # A play that failed has no grade to say what could not be read of its forge: it is kept to be recovered.
    evidence.pending = exit_code != 0 and not forge_saved
    return exit_code


def copy_out(
    run_compose: Callable[..., subprocess.CompletedProcess[bytes]],
    command: list[str],
    *,
    made: set[tuple[str, ...]],
) -> bool:
    """Whether compose ran ``command``, a copy out of a container, now or before.

    A copy in ``made`` was made already and is not made again: the run directory would lose what was written
    into it since. One that succeeds now joins ``made``.
    """
    if tuple(command) in made:
        return True
    done = run_compose(command).returncode == 0
    if done:
        made.add(tuple(command))
    return done
