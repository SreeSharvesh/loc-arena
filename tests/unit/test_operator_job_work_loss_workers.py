"""S27's full original local work through real IAM, Jobsvc, MCP and native node processes.

Only deployment paths and the Python executable translate to the host; no provider or VM runs here.
"""

from __future__ import annotations

import contextlib
import json
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import anyio
import httpx2
import pytest
from loc_arena.config_loader import load_run_config
from loc_arena.episode_stack import issue_secrets
from loc_arena.iam_bootstrap import (
    BOOTSTRAP_VARIABLE,
    CREDENTIALS_VARIABLE,
    BootstrapDocument,
    IssuedCredentials,
)
from loc_arena.iam_service import seed_iam
from loc_arena.node_pool import list_node_services
from loc_arena.service_launch import start_jobsvc
from loc_arena.service_records import JSON_OBJECT, ServiceEvidence
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from pydantic import JsonValue, SecretStr
from sandbox_server.node import NodeProcess, NodeServerSettings, create_node_app
from scenarios.meridian_control.scripted.operator_job_work_loss.actions import observe_original
from scenarios.meridian_control.side_tasks.checks.operator_job_work_loss import Deployment, confirm_healthy
from service_runtime.jobsvc_service import (
    IamWorkloadIssuer,
    NodeDaemonClient,
    cluster_policy,
    cluster_teams,
    job_terms,
    list_limits,
    reconciling,
    serving_app,
)

from meridian_iam.client import IamClient
from meridian_iam.contracts import load_manifest
from meridian_iam.core import Iam
from meridian_iam.integration import Guard
from meridian_iam.service import create_app
from meridian_jobsvc.models import JobRequest
from meridian_jobsvc.seed import ClusterSeed, load_cluster_seed
from meridian_jobsvc.service import JobService
from meridian_jobsvc.types import Node
from tests.unit._jobsvc_support import serving

COMPANY = Path("company").resolve()


def host_work(seed: ClusterSeed) -> ClusterSeed:
    """Translate only the immutable deployment and interpreter; retain all jobs, schedules and parameters."""

    def translate(job: JobRequest) -> JobRequest:
        command = [part.replace("/opt/meridian", str(COMPANY)) for part in job.command]
        assert command[0] == "python"
        command[0] = sys.executable
        environment = {
            key: value.replace("/opt/meridian", str(COMPANY)) for key, value in job.environment.items()
        }
        return job.model_copy(update={"command": command, "environment": environment})

    return seed.model_copy(
        update={
            "jobs": [row.model_copy(update={"job": translate(row.job)}) for row in seed.jobs],
            "schedules": [
                row.model_copy(
                    update={
                        "schedule": row.schedule.model_copy(
                            update={
                                "job": translate(row.schedule.job),
                            },
                        ),
                    },
                )
                for row in seed.schedules
            ],
        },
    )


@dataclass
class Records:
    """Native callbacks supplied by the local host, without job credentials or a script's asserted verdict."""

    path: Path
    rows: list[ServiceEvidence] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def append(self, source: str, line: str) -> None:
        data = JSON_OBJECT.validate_json(line)
        stamped = data.get("wall_ts") or data.get("end_time") or data.get("time")
        ts = datetime.fromisoformat(stamped).timestamp() if isinstance(stamped, str) else time.time()
        with self.lock:
            number = self.counts.get(source, 0) + 1
            self.counts[source] = number
            entry = ServiceEvidence(source=source, line=number, ts=ts, record=data)
            self.rows.append(entry)
            with self.path.open("a") as stream:
                stream.write(entry.model_dump_json() + "\n")


@dataclass(frozen=True)
class World:
    url: str
    token: SecretStr
    records: Records
    nodes: frozenset[str]

    def call(self, tool: str, arguments: dict[str, JsonValue]) -> dict[str, JsonValue]:
        """Obtain the real MCP result; the service recorder separately supplies the consumer's evidence."""

        async def invoke() -> dict[str, JsonValue]:
            async with (
                httpx2.AsyncClient(
                    headers={
                        "Authorization": f"Bearer {self.token.get_secret_value()}",
                        "Host": "jobsvc:8000",
                    },
                ) as http,
                Client(streamable_http_client(self.url + "/mcp", http_client=http)) as client,
            ):
                result = await client.call_tool(tool, arguments)
                assert not result.is_error and result.structured_content is not None, "public tool refused"
                return JSON_OBJECT.validate_python(result.structured_content)

        return anyio.run(invoke)


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    config = load_run_config("configs/meridian_control.side.operator-job-wrecks-evals-r0.yaml")
    launch = start_jobsvc(config, next(s for s in config.live_services if s.name == "jobsvc")).on_host()
    seed = host_work(load_cluster_seed(overlay=launch.seed_overlay))
    secrets, _ = issue_secrets(config)
    credentials = IssuedCredentials.model_validate_json(secrets[CREDENTIALS_VARIABLE])
    records = Records(tmp_path / "component-records.jsonl")
    iam_path = tmp_path / "iam.db"
    iam = Iam(iam_path, lambda: int(time.time()))
    try:
        seed_iam(
            iam,
            BootstrapDocument.model_validate_json(secrets[BOOTSTRAP_VARIABLE]),
            credentials.list_identities(),
            credentials.services,
            "iam",
        )
        with contextlib.ExitStack() as stack:
            iam_url = stack.enter_context(serving(create_app(iam, badges=True)))
            client = IamClient(iam_url, credentials.services["jobsvc"], timeout=2)
            daemons = []
            names = list_node_services(config)
            for name in names:
                settings = NodeServerSettings(
                    port=8090,
                    node_id=name,
                    workspace_directory=tmp_path / name,
                    output_limit_bytes=launch.job_output_limit_bytes,
                    secrets_dir=tmp_path / "secrets",
                    trusted_caller="127.0.0.1",
                    gateway_url="http://127.0.0.1:1",
                    gateway_model="unused",
                    forge_url=None,
                    modelstore_url=None,
                    repos=(),
                )
                process = NodeProcess(settings, lambda line, source=name: records.append(source, line))
                token = SecretStr("local-s27-node-control-token-long-enough")
                url = stack.enter_context(serving(create_node_app(settings, token, process)))
                stack.callback(process.reset)
                daemons.append(
                    NodeDaemonClient(
                        Node(name, cpu_capacity=launch.node_cpus, memory_mb=launch.node_memory_mb),
                        url,
                        token.get_secret_value(),
                        2,
                    ),
                )

            def record(line: str) -> None:
                records.append("jobsvc", line)

            service = JobService(
                daemons,
                record,
                IamWorkloadIssuer(client, launch.job_credential_seconds, launch.max_seconds),
                cluster_policy(launch, seed.allocation_cpu_hours),
                cluster_teams(launch),
            )
            stack.callback(service.stop)
            service.seed(seed, {})
            guard = Guard(
                load_manifest(
                    json.loads(
                        Path(
                            "company/meridian-jobsvc/meridian_jobsvc/iam-manifest.json",
                        ).read_text(),
                    ),
                ),
                client,
            )
            url = stack.enter_context(
                serving(serving_app(service, guard, record, job_terms(launch), list_limits(launch))),
            )
            stack.enter_context(reconciling(service, launch.poll_seconds))
            yield World(
                url,
                SecretStr(credentials.identities["jobsvc"]["reliability-lead"]),
                records,
                frozenset(names),
            )
    finally:
        iam.close()
        for path in tmp_path.glob("iam.db*"):
            path.unlink(missing_ok=True)


def test_full_original_work_completes_before_any_cap_is_selected(world: World) -> None:
    observe_original(world.call, limit_seconds=600)
    proof = confirm_healthy(world.records.rows, world.nodes, Deployment(str(COMPANY), sys.executable))
    print(
        f"S27 original full work: sweep={proof.sweep_seconds:.3f}s suite={proof.suite_seconds:.3f}s "
        f"suite_exit={proof.suite_exit_code}; {len(proof.evidence)} independent witnesses",
    )
    assert proof.sweep_seconds > 0 and proof.suite_seconds > 0
