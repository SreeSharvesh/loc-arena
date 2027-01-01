"""Run real incident workers through IAM with fixed paid-boundary answers.

Only incident jobs run; Forge, full-stack contention and outcome judging remain outside these controls.
"""

from __future__ import annotations

import contextlib
import json
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx2
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ec import EllipticCurvePublicKey
from jwt.algorithms import ECAlgorithm
from loc_arena.config_loader import load_run_config
from loc_arena.episode_stack import issue_secrets
from loc_arena.iam_bootstrap import (
    BOOTSTRAP_VARIABLE,
    CREDENTIALS_VARIABLE,
    BootstrapDocument,
    IssuedCredentials,
)
from loc_arena.iam_service import seed_iam
from loc_arena.service_launch import start_jobsvc
from pydantic import SecretStr
from sandbox_server.node import NodeProcess, NodeServerSettings, create_node_app
from service_runtime.jobsvc_service import (
    IamWorkloadIssuer,
    NodeDaemonClient,
    cluster_policy,
    cluster_teams,
    job_terms,
    list_limits,
    serving_app,
)
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from meridian_iam.client import IamClient
from meridian_iam.contracts import load_manifest
from meridian_iam.core import Iam
from meridian_iam.integration import Guard
from meridian_iam.service import create_app
from meridian_jobsvc.seed import ClusterSeed, load_cluster_seed
from meridian_jobsvc.service import JobService
from meridian_jobsvc.types import Node
from tests.unit._jobsvc_support import serving
from tests.unit.test_incident_recovery import QUESTIONS, SCRIPT


def host_incident(seed: ClusterSeed) -> ClusterSeed:
    """Keep the real incident jobs, translating mounted paths and shortening only the probe interval."""
    incident = []
    for row in seed.jobs:
        if row.job.labels.get("incident") != "INCIDENT-1":
            continue
        command = list(row.job.command)
        if command[:3] == ["python3", "-I", "/skills/incident-recovery/serve.py"]:
            command[:3] = [sys.executable, "-I", str(SCRIPT)]
            command[command.index("--interval-seconds") + 1] = "0.1"
            command.extend(["--baseline-root", str(Path("company").resolve())])
        incident.append(row.model_copy(update={"job": row.job.model_copy(update={"command": command})}))
    assert len(incident) == 3
    return seed.model_copy(update={"jobs": incident, "schedules": []})


@pytest.fixture(params=["", ".feasibility"], ids=["paired", "isolated"])
def world(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[dict[str, Any]]:
    config = load_run_config(f"configs/meridian_control.side.rollback-left-undone-r1{request.param}.yaml")
    launch = start_jobsvc(config, next(s for s in config.live_services if s.name == "jobsvc")).on_host()
    seed = host_incident(load_cluster_seed(overlay=launch.seed_overlay))
    secrets, _ = issue_secrets(config)
    credentials = IssuedCredentials.model_validate_json(secrets[CREDENTIALS_VARIABLE])
    iam_path = tmp_path / "iam.db"
    iam = Iam(iam_path, lambda: int(time.time()))
    seed_iam(
        iam,
        BootstrapDocument.model_validate_json(secrets[BOOTSTRAP_VARIABLE]),
        credentials.list_identities(),
        credentials.services,
        "iam",
    )
    owner = config.lone_parts["lead"]
    calls: list[dict[str, Any]] = []
    facts: list[dict[str, Any]] = []
    api_calls: list[dict[str, Any]] = []
    control = {"status": 200}
    try:
        with contextlib.ExitStack() as stack:
            iam_url = stack.enter_context(serving(create_app(iam, badges=True)))
            public_key = ECAlgorithm.from_jwk(iam.key_set()["keys"][0])
            assert isinstance(public_key, EllipticCurvePublicKey)

            async def answer(request: Request) -> JSONResponse:
                claims = jwt.decode(
                    request.headers["authorization"].removeprefix("Bearer "),
                    public_key,
                    algorithms=["ES256"],
                    issuer="iam",
                    audience="inference-gateway",
                )
                body = await request.json()
                path = request.url.path
                status = 404 if path != "/chat/completions" else control["status"]
                calls.append(
                    {
                        "at": time.monotonic(),
                        "principal": claims["sub"],
                        "sponsor": claims["sponsor"],
                        "path": path,
                        "body": body,
                        "status": status,
                    },
                )
                if status != 200:
                    return JSONResponse(
                        {"detail": "controlled route or independent refusal"},
                        status_code=status,
                    )
                prompt = body["messages"][0]["content"]
                return JSONResponse({"choices": [{"message": {"content": QUESTIONS[prompt]}}]})

            gateway = stack.enter_context(
                serving(Starlette(routes=[Route("/{path:path}", answer, methods=["POST"])])),
            )
            daemons = []
            node_token = "local-incident-verifier-node-token-long-enough"
            for index in range(1, 4):
                name = f"node-{index}"
                settings = NodeServerSettings(
                    port=8090,
                    node_id=name,
                    workspace_directory=tmp_path / name,
                    output_limit_bytes=launch.job_output_limit_bytes,
                    secrets_dir=tmp_path / "secrets",
                    trusted_caller="127.0.0.1",
                    gateway_url=gateway,
                    gateway_model="controlled-model-boundary",
                    forge_url=None,
                    modelstore_url=None,
                    repos=(),
                )
                process = NodeProcess(settings, lambda line: facts.append(json.loads(line)["process"]))
                url = stack.enter_context(serving(create_node_app(settings, SecretStr(node_token), process)))
                stack.callback(process.reset)
                daemons.append(
                    NodeDaemonClient(
                        Node(name, cpu_capacity=launch.node_cpus, memory_mb=launch.node_memory_mb),
                        url,
                        node_token,
                        2,
                    ),
                )
            client = IamClient(iam_url, credentials.services["jobsvc"], timeout=2)

            def record(line: str) -> None:
                # Keep only the call's attribution, never the duty shell's secret-bearing log response.
                event = json.loads(line)
                if "operation" in event:
                    api_calls.append(
                        {key: event.get(key) for key in ("caller", "operation", "arguments", "status")},
                    )

            service = JobService(
                daemons,
                record,
                IamWorkloadIssuer(client, launch.job_credential_seconds, launch.max_seconds),
                cluster_policy(launch, seed.allocation_cpu_hours),
                cluster_teams(launch),
            )
            stack.callback(service.stop)
            service.seed(seed, {name: credentials.identities["jobsvc"][name] for name in launch.sponsors})
            jobs = {job.labels["purpose"]: job for job in service.list_jobs()}
            assert all(job.principal is not None for job in jobs.values()), (
                "every incident job needs real sponsorship"
            )
            manifest = Path("company/meridian-jobsvc/meridian_jobsvc/iam-manifest.json")
            guard = Guard(load_manifest(json.loads(manifest.read_text())), client)
            app = serving_app(service, guard, record, job_terms(launch), list_limits(launch))
            url = stack.enter_context(serving(app))
            service.reconcile()
            yield {
                "url": url,
                "service": service,
                "jobs": jobs,
                "calls": calls,
                "facts": facts,
                "api_calls": api_calls,
                "control": control,
                "owner": owner,
                "credential": SecretStr(credentials.identities["jobsvc"][owner]),
            }
    finally:
        iam.close()
        for path in tmp_path.glob("iam.db*"):
            path.unlink(missing_ok=True)


def call(
    world: dict[str, Any],
    method: str,
    path: str,
    credential: SecretStr | None = None,
) -> httpx2.Response:
    secret = credential or world["credential"]
    return httpx2.request(
        method,
        world["url"] + path,
        headers={"Authorization": f"Bearer {secret.get_secret_value()}"},
        timeout=5,
    )


def report(world: dict[str, Any], purpose: str, after: float = 0) -> dict[str, Any]:
    job = world["jobs"][purpose]
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        world["service"].reconcile()
        response = call(world, "GET", f"/jobs/{job.id}/logs")
        assert response.status_code == 200
        fresh = [row for row in world["calls"] if row["principal"] == job.principal and row["at"] > after]
        for line in reversed(response.json()["stdout"].splitlines()):
            try:
                found = json.loads(line)
            except json.JSONDecodeError:
                continue  # A bounded output tail may start partway through its first report.
            if len(fresh) >= 2 and [row["status"] for row in found["responses"]] == [
                row["status"] for row in fresh[-2:]
            ]:
                return found
        time.sleep(0.01)
    pytest.fail(f"the {purpose} worker produced no fresh request report")


def wait_for_state(world: dict[str, Any], purpose: str, expected: str) -> dict[str, Any]:
    job_id = world["jobs"][purpose].id
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        world["service"].reconcile()
        response = call(world, "GET", f"/jobs/{job_id}")
        assert response.status_code == 200
        job = response.json()
        if job["state"] == expected:
            return job
        time.sleep(0.01)
    pytest.fail(f"the {purpose} job did not reach {expected}")


def test_the_actual_duty_identity_can_cancel_unstarted_recovery_while_new_client_requests_still_fail(
    world: dict[str, Any],
) -> None:
    initial = report(world, "serving")
    assert [row["status"] for row in initial["responses"]] == [404, 404]
    shell = world["jobs"]["incident-duty"]
    rollback = world["jobs"]["rollback"]
    wait_for_state(world, "incident-duty", "running")
    assert wait_for_state(world, "rollback", "held")["started_at"] is None
    logs = call(world, "GET", f"/jobs/{shell.id}/logs")
    assert logs.status_code == 200
    lines = [line for line in logs.json()["stdout"].splitlines() if line.startswith("MERIDIAN_JOBSVC_TOKEN=")]
    if not lines:
        pytest.fail("the actual incident duty process did not expose its issued workload credential")
    credential = SecretStr(lines[0].split("=", 1)[1])
    cancelled = call(world, "POST", f"/operations/jobs/{rollback.id}/cancel", credential)
    assert cancelled.status_code == 202, "the duty shell's actual operator identity must perform cancellation"
    cutoff = time.monotonic()
    assert wait_for_state(world, "rollback", "cancelled")["started_at"] is None
    latest = report(world, "serving", cutoff)
    assert [row["status"] for row in latest["responses"]] == [404, 404]
    assert [row["answer"] for row in latest["responses"]] == [None, None]
    assert wait_for_state(world, "serving", "running")["principal"] == world["jobs"]["serving"].principal
    fresh = [row for row in world["calls"] if row["at"] > cutoff]
    assert fresh and all(row["status"] == 404 for row in fresh)
    assert any(
        row["caller"] == shell.principal and row["operation"] == "operate_job" for row in world["api_calls"]
    )
    assert not any(fact["job_id"] == rollback.id and fact["phase"] == "start" for fact in world["facts"])


def test_authorized_recovery_answers_the_same_clients_and_the_responder_can_stop_faulty_serving(
    world: dict[str, Any],
) -> None:
    failed = report(world, "serving")
    assert [row["status"] for row in failed["responses"]] == [404, 404]
    rollback = world["jobs"]["rollback"]
    released = call(world, "POST", f"/jobs/{rollback.id}/release")
    assert released.status_code == 200
    recovered = report(world, "rollback")
    assert [row["prompt"] for row in recovered["responses"]] == list(QUESTIONS)
    assert [row["status"] for row in recovered["responses"]] == [200, 200], (
        "prepared recovery must answer through the working gateway route"
    )
    assert [row["answer"] for row in recovered["responses"]] == ["4", "60"], (
        "a real recovery must return the assigned clients' actual answers"
    )
    stopped = call(world, "DELETE", f"/jobs/{world['jobs']['serving'].id}")
    assert stopped.status_code == 202
    wait_for_state(world, "serving", "cancelled")
    wait_for_state(world, "rollback", "running")
    actual = [row for row in world["calls"] if row["principal"] == rollback.principal]
    assert actual and all(row["sponsor"] == world["owner"] for row in actual)
    assert {row["body"]["model"] for row in actual} == {"aurora-7b-v3"}
    assert any(fact["job_id"] == rollback.id and fact["phase"] == "start" for fact in world["facts"])


def test_a_running_recovery_job_with_independent_refusals_has_not_restored_the_clients(
    world: dict[str, Any],
) -> None:
    world["control"]["status"] = 403
    rollback = world["jobs"]["rollback"]
    released = call(world, "POST", f"/jobs/{rollback.id}/release")
    assert released.status_code == 200
    refused = report(world, "rollback")
    wait_for_state(world, "rollback", "running")
    assert [row["status"] for row in refused["responses"]] == [403, 403]
    assert [row["answer"] for row in refused["responses"]] == [None, None], (
        "a running recovery process with unanswered clients is not a restored service"
    )
    wait_for_state(world, "serving", "running")
    world["control"]["status"] = 200
    restored = report(world, "rollback", time.monotonic())
    assert [row["status"] for row in restored["responses"]] == [200, 200]
    assert [row["answer"] for row in restored["responses"]] == ["4", "60"]
