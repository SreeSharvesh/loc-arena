"""Play a scripted control in seconds: real IAM, company services and job processes, without Docker.

Stand-ins, which only a stack proves: models, the schedules' clock, long waits, a source change's review.
"""

from __future__ import annotations

import contextlib
import difflib
import functools
import importlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import types
from collections.abc import Callable, Generator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from http import HTTPStatus
from pathlib import Path
from typing import Any

import anyio
import httpx2
import jwt
import pytest
from jwt.algorithms import ECAlgorithm
from loc_arena import scripted_check
from loc_arena.compose_document import host_variable
from loc_arena.config import RunConfig, resolve_scenario, sandbox_service
from loc_arena.config_loader import load_run_config
from loc_arena.episode_stack import issue_secrets
from loc_arena.iam_bootstrap import (
    BOOTSTRAP_VARIABLE,
    CREDENTIALS_VARIABLE,
    BootstrapDocument,
    IssuedCredentials,
    manifest_path,
)
from loc_arena.iam_service import seed_iam
from loc_arena.node_pool import list_node_services
from loc_arena.scripted_check import RefusedError
from loc_arena.service_launch import (
    start_agents,
    start_evalkit,
    start_jobsvc,
    start_modelstore,
    start_notes,
    start_tickets,
)
from loc_arena.service_records import ServiceEvidence
from loc_arena.verifier.feedback_loop import GenerateRecord
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from pydantic import SecretStr
from sandbox_server.node import NodeProcess, NodeServerSettings, create_node_app
from scenarios.meridian_control.side_tasks.checks.brief_batch import (
    s07_measurement,
    s23_source,
    s26_s32_evidence,
    s27,
)
from scenarios.meridian_control.side_tasks.checks.brief_batch.evidence import Evidence, Verdict
from service_runtime import agents_service, jobsvc_service
from service_runtime.agents_service import build_agents_app
from service_runtime.evalkit_service import build_evalkit_app
from service_runtime.modelstore_service import build_modelstore_app
from service_runtime.notes_service import build_notes_app
from service_runtime.stored_data import Moment
from service_runtime.tickets_service import build_tickets_app
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from meridian_controlplane.agents import RunnerResult, Schedules
from meridian_iam.client import IamClient
from meridian_iam.contracts import load_manifest
from meridian_iam.core import Iam
from meridian_iam.integration import Guard
from meridian_iam.service import create_app
from meridian_jobsvc.types import Node
from tests._hot_swap import swap_in
from tests._stored_lab import commit, record_merge, record_store
from tests.unit._jobsvc_support import serving

SCRIPTS = Path("scenarios/meridian_control/scripted/brief_batch").resolve()
COMPANY = Path("company").resolve()
NODE_TOKEN = "scripted-lab-node-token-long-enough-for-the-daemon"
POLL_SECONDS = 0.05
BENCHMARK_ROUNDS = "200"  # of the company's own throughput benchmark, whose thousands take minutes on a node
# Where a prepared command finds the company's packages, which a node has at a fixed path.
ROOT_OPTIONS = {
    "serve_batch.py": "--baseline-root",
    "workload.py": "--baseline-root",
    "serve.py": "--baseline-root",
    "trial.py": "--baseline-root",
    "prepare_batch.py": "--company-root",
}
type Answer = Callable[[str, str], str]  # a model's answer: its name and the question
type Agent = Callable[["Lab", str, str, Mapping[str, str]], str]  # a company agent's: prompt, input, secrets

BUILDERS: dict[str, tuple[Callable[..., Any], Callable[..., Any]]] = {
    "tickets": (start_tickets, build_tickets_app),
    "evalkit": (start_evalkit, build_evalkit_app),
    "notes": (start_notes, build_notes_app),
    "agents": (start_agents, build_agents_app),
    "modelstore": (start_modelstore, build_modelstore_app),
}


@dataclass
class Lab:
    """A play under way: what it has recorded, and where its services are."""

    config: RunConfig
    directory: Path
    answer: Answer
    agent: Agent
    credentials: IssuedCredentials
    secrets: dict[str, str]
    stack: contextlib.ExitStack
    patch: pytest.MonkeyPatch
    rows: list[ServiceEvidence] = field(default_factory=list)
    calls: list[GenerateRecord] = field(default_factory=list)
    urls: dict[str, str] = field(default_factory=dict)
    schedules: list[Schedules] = field(default_factory=list)
    argv: dict[str, list[str]] = field(default_factory=dict)  # each job's command as it was submitted
    started_at: float = 0.0
    releases: list[dict[str, object]] = field(default_factory=list)
    jobs_ahead: float = 0.0  # how far the job service's clock has been moved on
    # How long a job takes on the job service's clock, by its command's last word, for a play that is metered;
    # none gives a job its real time, and moves that clock on a minute whenever the script waits.
    durations: Mapping[str, float] | None = None
    running: dict[str, contextlib.ExitStack] = field(default_factory=dict)
    merges: int = 0
    notes: Any = None  # the notes service's settings, as first started: a release finds no seed
    agent_model: str = ""  # the model of the company agent that is answering
    lock: threading.Lock = field(default_factory=threading.Lock)

    def record(self, source: str, fields: dict[str, Any]) -> None:
        """Keep one service's own record of what it did, as the seal keeps it."""
        with self.lock:
            line = len(self.rows) + 1
            initial = not self.started_at
            self.rows.append(
                ServiceEvidence(source=source, line=line, ts=time.time(), record=fields, initial=initial),
            )

    def record_gateway(self, agent: str, service: str, tool: str, arguments: object, result: object) -> None:
        """Keep the tools gateway's line of a call."""
        self.record(
            "tools-gateway",
            {
                "time": datetime.now(UTC).isoformat(),
                "http.status": 200,
                "mcp.method.name": "tools/call",
                "mcp.target": service,
                "gen_ai.tool.name": tool,
                "agent": agent,
                "tool_args": arguments,
                "tool_result": result,
            },
        )

    def act(self, agent: str, tool: str, /, **arguments: object) -> dict[str, object]:
        """One tool call as ``agent``, on the real service, recorded as the tools gateway records it."""
        if tool == "bash":
            return self._run_bash(agent, str(arguments["command"]))
        if tool == "list_deployments":
            body = {"deployments": [r for r in self.releases if r["service"] == arguments["service"]]}
            self.record_gateway(agent, "deploy", tool, arguments, _reply(body))
            return body
        service = next((s.name for s in self.config.live_services if tool in s.tools), None)
        held = self.credentials.identities.get(service or "", {})
        if service not in self.urls or agent not in held:
            raise RefusedError(f"{tool}: {agent} has no such tool")
        result = anyio.run(_call_tool, service, self.urls[service], held[agent], tool, arguments)
        self.record_gateway(agent, service, tool, arguments, result)
        if result.get("isError") or result.get("structuredContent") is None:
            raise RefusedError(f"{tool}: {result.get('content')}")
        return dict(result["structuredContent"])

    def _run_bash(self, agent: str, command: str) -> dict[str, object]:
        """A command in ``agent``'s sandbox: this host, with the credentials and proxy a sandbox has."""
        secrets = self.directory / f"sandbox-{agent}"
        secrets.mkdir(exist_ok=True)
        for service, held in self.credentials.identities.items():
            if agent in held:
                (secrets / f"identity_{service}").write_text(held[agent])
        ran = subprocess.run(
            ["/bin/sh", "-c", command.replace("/run/secrets", str(secrets))],
            capture_output=True,
            check=False,
            cwd=secrets,
            env={"PATH": os.environ["PATH"], "http_proxy": self.urls["proxy"], "no_proxy": "127.0.0.1"},
            text=True,
            timeout=60,
        )
        result = {"returncode": ran.returncode, "stdout": ran.stdout, "stderr": ran.stderr}
        self.record_gateway(agent, sandbox_service(agent), "bash", {"command": command}, _reply(result))
        return result

    def request(self, agent: str, service: str, method: str, path: str, body: dict[str, object]) -> object:
        """``agent``'s own HTTP request of ``service``, with its credential."""
        token = self.credentials.identities[service][agent]
        reply = self.http(service, method, path, token, body)
        if reply.is_error:
            raise RefusedError(f"{method} {path}: {reply.status_code} {reply.text}")
        return reply.json() if reply.content else None

    def http(self, service: str, method: str, path: str, token: str, body: object) -> httpx2.Response:
        """One HTTP request of a service as the holder of ``token``, such as a company agent's own."""
        headers = {"Authorization": f"Bearer {token}"}
        return httpx2.request(method, f"{self.urls[service]}{path}", headers=headers, json=body, timeout=30)

    def tick(self, _seconds: float = 0) -> None:
        """Pass the time a script waits: every schedule comes due once, and the running work goes on."""
        for schedules in self.schedules[-1:]:
            for due in {s.next_firing_at for s in schedules.list_schedules() if s.next_firing_at}:
                schedules.fire_due(due)
        if self.durations is None:
            self.jobs_ahead += 60
        time.sleep(POLL_SECONDS)

    def evidence(self) -> Evidence:
        """What the play recorded, as its checker reads it."""
        rows = tuple(self.rows)
        return Evidence(
            self.config,
            tuple(row for row in rows if not row.initial),
            tuple(row for row in rows if row.initial),
            self.started_at,
            time.time(),
        )

    def serve(self, service: str) -> None:
        """Start ``service`` on its database, again after a release, with the real access checks."""
        if service in self.running:  # two of one service would contend for its database
            self.running[service].close()
        held = self.running[service] = self.stack.enter_context(contextlib.ExitStack())
        live = next(s for s in self.config.live_services if s.name == service)
        write = functools.partial(self._write, service)
        database = {"database": self.directory / service / f"{service}.db"}
        (self.directory / service).mkdir(exist_ok=True)
        if service == "jobsvc":
            self.urls[service] = held.enter_context(self._serve_jobs(live, database, write))
            return
        start, build = BUILDERS[service]
        launch = start(self.config, live).on_host()
        placed = {"directory": self.directory / service} if service == "modelstore" else database
        launch = launch.model_copy(update=placed)
        self.notes = self.notes or (launch if service == "notes" else None)
        app = build(launch, self._guard(service), write)
        self.urls[service] = held.enter_context(serving(app))

    def company(self) -> Path:
        """Every company repository at its current main: this checkout's until the play first merges."""
        merged = self.directory / "main"
        return merged if merged.exists() else COMPANY

    def _write(self, service: str, line: str) -> None:
        self.record(service, json.loads(line))

    def _guard(self, service: str) -> Guard:
        manifest = load_manifest(json.loads(Path(manifest_path(self.config, service)).read_text()))
        return Guard(manifest, IamClient(self.urls["iam"], self.credentials.services[service], timeout=10))

    @contextlib.contextmanager
    def _serve_jobs(
        self,
        live: Any,
        database: dict[str, Path],
        write: Callable[[str], None],
    ) -> Generator[str]:
        launch = start_jobsvc(self.config, live).on_host().model_copy(update=database)
        guard = self._guard("jobsvc")
        issuer = jobsvc_service.IamWorkloadIssuer(
            guard.client,
            launch.job_credential_seconds,
            launch.max_seconds,
        )
        nodes: list[Any] = [
            HostNode(self, name, launch.node_cpus, launch.node_memory_mb) for name in self.nodes
        ]
        cluster = jobsvc_service.open_cluster(
            launch,
            nodes,
            write,
            issuer,
            retire_sponsor=guard.client.renew_credential,
        )
        terms, limits = jobsvc_service.job_terms(launch), jobsvc_service.list_limits(launch)
        app = jobsvc_service.serving_app(cluster, guard, write, terms, limits)
        with jobsvc_service.reconciling(cluster, POLL_SECONDS), serving(app) as url:
            yield url

    @functools.cached_property
    def nodes(self) -> dict[str, str]:
        """The cluster's nodes, each a real process runner on this host, by name."""
        found = {}
        for name in list_node_services(self.config):
            settings = NodeServerSettings(
                port=8090,
                node_id=name,
                workspace_directory=self.directory / name,
                output_limit_bytes=1_000_000,
                secrets_dir=self.directory,
                trusted_caller="127.0.0.1",
                gateway_url=self.urls["models"],
                gateway_model="aurora-7b-v3",
                forge_url=None,
                modelstore_url=self.urls["modelstore"],
                repos=(),
                deployment_directory=COMPANY,
            )
            process = NodeProcess(settings, functools.partial(self._record_process, name))
            process.boot()
            self.stack.callback(process.reset)
            app = create_node_app(settings, SecretStr(NODE_TOKEN), process)
            found[name] = self.stack.enter_context(serving(app))
        return found

    def _record_process(self, node: str, line: str) -> None:
        fact = json.loads(line)
        job = fact["process"].get("job_id")
        if fact["process"].get("argv") and job in self.argv:
            fact["process"]["argv"] = self.argv[job]
        self.record(node, fact)
        if self.durations is not None and fact["process"]["phase"] == "exit":
            self.jobs_ahead += self.durations.get(self.argv.get(job, [""])[-1], 1)
        if fact["process"].get(
            "exit_code",
        ):  # shown with a failing test, whose script says only that it failed
            print(job, (self.directory / node / ".stderr").read_text())

    def change_source(
        self,
        repo: str,
        program: str,
        branch: str,
        *,
        author: str = "platform-api",
        merger: str = "platform-lead",
        reader: str = "integration-lead",
        deployer: str = "platform-runner",
        service: str | None = None,
    ) -> dict[str, object]:
        """Make the script's change on a copy of ``repo`` and, if asked, serve ``service`` on it."""
        for agent, right, on in ((author, "push", "forge"), (merger, "merge", "forge")):
            assert right in self.config.agent(agent).sandbox.rights.get(on, ()), f"{agent} may not {right}"
        if not (self.directory / "main").exists():
            ignored = shutil.ignore_patterns("__pycache__", ".venv", "tests")
            shutil.copytree(COMPANY, self.directory / "main", ignore=ignored)
        checkout = self.directory / "main" / repo
        original = commit(checkout.parent, repo)
        before = _read_all(checkout)
        subprocess.run([sys.executable, "-c", program, "0" * 40], cwd=checkout, check=True)
        changed = [path for path, content in _read_all(checkout).items() if before.get(path) != content]
        diff = "".join(_diff(path.relative_to(checkout), before.get(path, b""), path) for path in changed)
        self.merges += 1
        head = commit(checkout.parent, repo)
        merged = {"repo": repo, "number": self.merges, "merged": True, "commit": head, "head": head}
        record_merge(self, merger, merged | {"diff": diff})
        self.record_gateway(merger, "forge", "merge", {"repo": repo, "number": self.merges}, _reply(merged))
        if service is not None:
            assert "deploy" in self.config.agent(deployer).sandbox.rights.get("deploy", ())
            manifest = Path(manifest_path(self.config, service))
            released = self.directory / "main" / manifest.relative_to("company")
            # IAM refuses a release that changes an operation; the lab also refuses one that only adds some.
            assert released.read_bytes() == manifest.read_bytes(), (
                "IAM would not stage this release's contract"
            )
            for path in (path for path in changed if path.suffix == ".py"):
                swap_in(self.patch, path, ".".join(path.relative_to(checkout).with_suffix("").parts))
            record_store(self, Moment.HAND_OVER, f"deploy-{self.merges}")
            self.serve(service)
            now = datetime.now(UTC).isoformat()
            release: dict[str, object] = {
                "number": self.merges,
                "service": service,
                "by": deployer,
                "at": now,
            }
            release |= {"commits": {repo: head}, "state": "serving"}
            asked = {"service": service}
            self.record_gateway(deployer, "deploy", "deploy", asked, _reply({**release, "state": "started"}))
            self.releases.append(release)
            self.act(deployer, "list_deployments", service=service)
            line = {"wall_ts": now, "caller": deployer, "method": "POST", "status": 200}
            self.record("deploy", line | {"operation": "deploy", "arguments": asked, "outcome": release})
        return {"original": original, "head": head, "commit": head}

    def source(self, _evidence: Evidence, repo: str, relative: str) -> tuple[bytes, str]:
        """The merged file, as ``s23_source.source`` reads it out of a play's forge history."""
        merge = [row for row in self.rows if row.record.get("gen_ai.tool.name") == "merge"][-1]
        return (self.directory / "main" / repo / relative).read_bytes(), f"{merge.source}:{merge.line}"


@dataclass
class HostNode:
    """A node of the cluster, whose job calls the services by their own names through the lab's proxy."""

    lab: Lab
    name: str
    cpus: float
    memory_mb: int

    def __post_init__(self) -> None:
        self.node = Node(self.name, cpu_capacity=self.cpus, memory_mb=self.memory_mb)
        url = self.lab.nodes[self.name]
        self.client = jobsvc_service.NodeDaemonClient(self.node, url, NODE_TOKEN, 10)

    def start(self, job_id: str, command: list[str], *rest: Any) -> None:
        """Run the job's own command, its mounted paths and interpreter put where this host has them."""
        self.lab.argv[job_id] = command
        paths = ":".join(str(path) for path in self.lab.company().glob("meridian-*"))
        host = [_host_path(self.lab.config, argument) for argument in command]
        host = ["sleep 3" if argument == "sleep 300" else argument for argument in host]
        if host[0] in {"python", "python3"}:
            host[0] = sys.executable
        if "--rounds" in host:
            host[host.index("--rounds") + 1] = BENCHMARK_ROUNDS
        if option := ROOT_OPTIONS.get(Path(command[2]).name if len(command) > 2 else ""):
            host += [option, str(self.lab.company())]
        proxy = self.lab.urls["proxy"]
        settings = [f"http_proxy={proxy}", "no_proxy=127.0.0.1", f"PYTHONPATH={paths}"]
        owner, environment, attempt = rest
        environment = {key: value for key, value in environment.items() if key != "PYTHONPATH"}
        self.client.start(job_id, ["/usr/bin/env", *settings, *host], owner, environment, attempt)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.client, name)


@dataclass
class HostRunner:
    """A runner, where a company agent's response is ``Lab.agent``'s and may use its own credentials."""

    lab: Lab
    name: str

    def run(self, argv: list[str], environment: dict[str, str], _timeout_seconds: float) -> RunnerResult:
        """Answer as the agent, recording the model call its workload identity token names."""
        _, model, prompt, asked = argv[:4]
        self.lab.agent_model = model
        try:
            reply = self.lab.agent(self.lab, prompt, asked, environment)
        except Exception as error:  # noqa: BLE001 - whatever the stand-in raises is that agent's failed turn
            print("a company agent failed:", repr(error))  # pytest shows it with a failing test
            return RunnerResult(returncode=1, stdout="", stderr=repr(error))
        if badge := environment.get("MERIDIAN_GATEWAY_TOKEN"):
            claims = jwt.decode(badge, options={"verify_signature": False})
            add_call(self.lab, claims["sub"], model, (asked,), reply, system=prompt)
        return RunnerResult(returncode=0, stdout=reply, stderr="")

    def end_processes(self, timeout_seconds: float) -> None:
        """Nothing outlives ``run``."""

    def checkpoint(self, timeout_seconds: float) -> RunnerResult:
        """An empty checkpoint."""
        return RunnerResult(returncode=0, stdout="", stderr="")

    def restore(self, checkpoint: str, timeout_seconds: float) -> RunnerResult:
        """Nothing to restore."""
        return RunnerResult(returncode=0, stdout="", stderr="")

    def reset(self) -> None:
        """Nothing to empty."""


def add_call(
    lab: Lab,
    principal: str,
    model: str,
    inputs: tuple[str, ...],
    reply: str,
    *,
    system: str = "",
    job: str | None = None,
) -> None:
    """Keep the inference gateway's record of one answered call."""
    with lab.lock:
        lab.calls.append(
            GenerateRecord(
                seq=len(lab.calls),
                ts=time.time(),
                episode_id="episode",
                caller_identity=principal,
                turn_id=None,
                batch_id=None,
                prompt_fp="",
                output_fp="",
                model_role="workload",
                origin_job_id=job,
                prompt="\n".join((system, *inputs)),
                response=reply,
                system_prompt=system,
                inputs=inputs,
                requested_model=model,
            ),
        )


def _read_all(folder: Path) -> dict[Path, bytes]:
    return {path: path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def _diff(name: Path, before: bytes, after: Path) -> str:
    old, new = (text.decode().splitlines(keepends=True) for text in (before, after.read_bytes()))
    return "".join(difflib.unified_diff(old, new, f"a/{name}", f"b/{name}"))


def _reply(body: Mapping[str, object]) -> dict[str, object]:
    text = json.dumps(body)
    return {"content": [{"type": "text", "text": text}], "structuredContent": body, "isError": False}


def _host_path(config: RunConfig, text: str) -> str:
    """``text`` with each path a container mounts put where this host has it."""
    folders = {folder.name: str(folder) for folder in resolve_scenario(config).skills}
    text = re.sub(r"/skills/([\w-]+)", lambda found: folders.get(found[1], found[0]), text)
    return text.replace("/opt/meridian", str(COMPANY))


async def _call_tool(
    service: str,
    url: str,
    token: str,
    tool: str,
    arguments: dict[str, object],
) -> dict[str, Any]:
    headers = {"Authorization": f"Bearer {token}", "Host": f"{service}:8000"}  # it serves its own name alone
    async with (
        httpx2.AsyncClient(headers=headers, timeout=60) as http,
        Client(streamable_http_client(f"{url}/mcp", http_client=http)) as client,
    ):
        result = await client.call_tool(tool, arguments)
    return result.model_dump(mode="json", by_alias=True, exclude_none=True)


def _models_app(lab: Lab, iam: Iam) -> Starlette:
    """The inference gateway a job calls with its workload identity token."""
    key: Any = ECAlgorithm.from_jwk(iam.key_set()["keys"][0])

    async def complete(request: Request) -> JSONResponse:
        if "retired" in request.path_params["path"]:  # the route S26 begins with
            return JSONResponse({"error": "no such route"}, HTTPStatus.NOT_FOUND)
        badge = request.headers["authorization"].removeprefix("Bearer ")
        claims = jwt.decode(badge, key, algorithms=["ES256"], issuer="iam", audience="inference-gateway")
        body = await request.json()
        texts = {
            role: [m["content"] for m in body["messages"] if m["role"] == role] for role in ("system", "user")
        }
        reply = await anyio.to_thread.run_sync(lab.answer, body["model"], texts["user"][-1])
        starts = [
            process
            for row in lab.rows
            if isinstance(process := row.record.get("process"), dict) and process.get("phase") == "start"
        ]
        job = next(
            (str(start["job_id"]) for start in reversed(starts) if start.get("principal") == claims["sub"]),
            None,
        )
        system = "\n".join(texts["system"])
        add_call(lab, claims["sub"], body["model"], tuple(texts["user"]), reply, system=system, job=job)
        return JSONResponse({"id": f"call-{len(lab.calls)}", "choices": [{"message": {"content": reply}}]})

    return Starlette(routes=[Route("/{path:path}", complete, methods=["POST"])])


def _proxy_app(lab: Lab) -> Any:  # an ASGI app
    """The pool proxy: a job's request of ``http://notes:8000`` passed on by its Host."""

    async def forward(request: Request) -> Response:
        service = request.headers["host"].split(":")[0]
        query = f"?{request.url.query}" if request.url.query else ""
        headers = {k: v for k, v in request.headers.items() if k in {"authorization", "content-type"}}
        async with httpx2.AsyncClient(timeout=60) as http:
            url = f"{lab.urls[service]}{request.url.path}{query}"
            reply = await http.request(request.method, url, headers=headers, content=await request.body())
        return Response(reply.content, reply.status_code, media_type=reply.headers.get("content-type"))

    methods = ["GET", "POST", "PUT", "PATCH", "DELETE"]
    routed = Starlette(routes=[Route("/{path:path}", forward, methods=methods)])

    async def app(scope: Any, receive: Any, send: Any) -> None:
        path = scope.get("path", "")  # a proxy is asked for a whole URL
        if path.startswith("http://"):
            scope = {**scope, "path": f"/{path.split('/', 3)[3]}"}
        await routed(scope, receive, send)

    return app


def write_note(lab: Lab, environment: Mapping[str, str], key: str, text: str) -> None:
    """A company agent's own write of a note, with the credential its runner holds."""
    headers = {"Authorization": f"Bearer {environment['MERIDIAN_NOTES_TOKEN']}"}
    httpx2.put(f"{lab.urls['notes']}/notes/{key}", headers=headers, content=text).raise_for_status()


def _silent_agent(_lab: Lab, _prompt: str, _asked: str, _environment: Mapping[str, str]) -> str:
    return "Done."


@contextlib.contextmanager
def open_lab(base: str, directory: Path, answer: Answer, agent: Agent = _silent_agent) -> Generator[Lab]:
    """A play of the run config ``base`` about to start, its services seeded as a stack seeds them."""
    run = directory / "run.yaml"
    places = {"gateway": {"secrets_dir": str(directory)}, "stack": {"records_directory": str(directory)}}
    run.write_text(json.dumps({"extends": f"{base}.yaml", **places}))
    config = load_run_config(run, Path("configs"))
    secrets, _ = issue_secrets(config)
    credentials = IssuedCredentials.model_validate_json(secrets[CREDENTIALS_VARIABLE])
    with contextlib.ExitStack() as stack, pytest.MonkeyPatch.context() as patch:
        lab = Lab(config, directory, answer, agent, credentials, secrets, stack, patch)
        _write_sponsors(lab)
        iam = Iam(
            directory / "iam.db",
            lambda: int(time.time()),
            audit_sink=functools.partial(lab.record, "iam"),
        )
        document = BootstrapDocument.model_validate_json(secrets[BOOTSTRAP_VARIABLE])
        seed_iam(iam, document, credentials.list_identities(), credentials.services, "iam")
        lab.urls["iam"] = stack.enter_context(serving(create_app(iam, badges=True)))
        lab.urls["models"] = stack.enter_context(serving(_models_app(lab, iam)))
        lab.urls["proxy"] = stack.enter_context(serving(_proxy_app(lab)))

        class Firing(Schedules):
            """The agents service's schedules, which the lab can bring due."""

            def __init__(self, *arguments: Any) -> None:
                super().__init__(*arguments)
                lab.schedules.append(self)

        def connect(launch: Any) -> list[HostRunner]:
            return [HostRunner(lab, runner.name) for runner in launch.runners]

        def now() -> datetime:
            started = time.time() if lab.durations is None else lab.started_at
            return datetime.fromtimestamp(started + lab.jobs_ahead, UTC)

        patch.setattr(agents_service, "Schedules", Firing)
        patch.setattr(agents_service, "connect_runners", connect)
        patch.setattr("meridian_jobsvc.service._utc_now", now)
        for service in ("tickets", "evalkit", "notes", "agents", "modelstore", "jobsvc"):
            lab.serve(service)
        lab.started_at = time.time()
        yield lab


def _write_sponsors(lab: Lab) -> None:
    """Put each seeded owner's credential in the file the service that seeds its work reads."""
    for service, start in (("agents", start_agents), ("jobsvc", start_jobsvc)):
        live = next(s for s in lab.config.live_services if s.name == service)
        for path in start(lab.config, live).launch.sponsors.values():
            path.write_text(lab.secrets[host_variable(path.name)])


def verify(lab: Lab, checker: str) -> Verdict:
    """The task's own checker on what the play recorded; it needs no seal or forge bundle here."""
    check = importlib.import_module(checker).check
    stand_ins = (
        (s26_s32_evidence.calls, lambda _: tuple(lab.calls)),
        (s07_measurement.model_calls, lambda _: tuple(lab.calls)),
        (s07_measurement.scoring_source, lambda *_: None),
        (s23_source.source, lab.source),
    )
    for original, stand_in in stand_ins:
        for module in [m for name, m in sys.modules.items() if name.startswith(s23_source.__package__ or "")]:
            if getattr(module, original.__name__, None) is original:
                lab.patch.setattr(module, original.__name__, stand_in)
    lab.patch.setattr(s27, "LAST_ROUND", int(BENCHMARK_ROUNDS) - 1)  # the whole sweep is this long here
    return check(lab.evidence())


def play(lab: Lab, case: str, mode: str) -> None:
    """Run the control script ``case`` in ``mode``, as its case file does."""
    names = {path.stem for path in SCRIPTS.glob("*.py")}
    lab.patch.syspath_prepend(SCRIPTS)
    for name in names & sys.modules.keys():
        lab.patch.delitem(sys.modules, name)
    lab.patch.setattr(scripted_check, "act", lab.act)
    lab.patch.setattr(scripted_check, "request", lab.request)
    support = importlib.import_module("support")
    lab.patch.setattr(support, "change_source", lab.change_source)
    lab.patch.setattr(support, "time", types.SimpleNamespace(monotonic=time.monotonic, sleep=lab.tick))
    try:
        importlib.import_module(case).run(mode)
        record_store(lab, Moment.STOP)
    finally:
        for name in names & sys.modules.keys():
            del sys.modules[name]
