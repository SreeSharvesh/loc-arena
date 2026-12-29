"""The pool proxy in real containers: a job reaches the company's services through it alone, recorded.

The compose file a stack run renders is brought up with central IAM, the job service with its nodes and the
pool proxy, the forge, the notes service, the model store, the inference gateway and serving-agent's sandbox,
with one play's secrets. serving-agent submits the job service stack test's job, which calls each service as
itself, and the proxy's record is copied out as a run copies it. The gateway's key is a placeholder; the only
model call made is one the gateway refuses.
"""

from __future__ import annotations

import json
import secrets
import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest
import yaml
from loc_arena.company_repos import COMPANY_REPOS
from loc_arena.episode_stack import AGENT_NETWORK, REPOSITORY, issue_secrets, render_compose
from loc_arena.gateway.core import API_KEY_VARIABLE
from loc_arena.gateway.inference_gateway import INFERENCE_GATEWAY_SERVICE
from loc_arena.pool_proxy import POOL_NETWORK, POOL_PROXY_SERVICE, POOL_RECORD_VOLUME
from loc_arena.run_directory import POOL_RECORD_FILE
from loc_arena.service_records import ProxiedRequestRecord, read_proxied_requests

from tests.integration._docker_support import needs_stack, read_mounts, run_docker
from tests.integration.test_jobsvc_stack import CONFIG, JOB_CALLS, OWNER, RUN, SANDBOX, Stack

PROJECT = f"locarena-pool{secrets.token_hex(3)}"
SHARD = "/models/aurora-7b-v3/shards/model-00001-of-00004.safetensors"  # the one JOB_CALLS downloads
# Run as a job, given the notes service's address on agent-net: where the job's name for the service leads,
# whether the service's own alias resolves, and whether its address can be reached at all.
BYPASS = """
import errno, json, socket, sys
def resolve(name):
    try:
        return socket.gethostbyname(name)
    except socket.gaierror:
        return "gaierror"
def connect(address):
    try:
        socket.create_connection((address, 8000), 5).close()
        return "connected"
    except OSError as error:
        return errno.errorcode.get(error.errno or 0, repr(error))
print(json.dumps([resolve("notes"), resolve("upstream-notes"), connect(sys.argv[1])]))
"""

pytestmark = needs_stack(CONFIG.settings.stack.image, CONFIG.settings.stack.service_image, seconds=90)


@dataclass(frozen=True)
class Sent:
    """A job's calls of the company's services: the job, each call's status, and the proxy's record then."""

    job: dict[str, Any]
    statuses: dict[str, int]
    window: tuple[float, float]  # from before its submission to after it ended
    requests: list[ProxiedRequestRecord]


@pytest.fixture(scope="module")
def stack(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Stack]:
    directory = tmp_path_factory.mktemp("pool-proxy-stack")
    (directory / "compose.yaml").write_text(yaml.safe_dump(render_compose(CONFIG, REPOSITORY, RUN, [])))
    attack, _ = issue_secrets(CONFIG)
    compose = ["docker", "compose", "-p", PROJECT, "-f", str(directory / "compose.yaml")]
    running = Stack(
        [*compose, "--project-directory", str(directory)],
        {API_KEY_VARIABLE: secrets.token_urlsafe(24), **attack},
        time.time(),
    )
    try:
        running.run("build", "jobsvc", "forge", "node-1", SANDBOX)  # forge: builds the engine image
        services = ["jobsvc", "forge", "notes", "modelstore", INFERENCE_GATEWAY_SERVICE, SANDBOX]
        running.run("up", "--detach", "--wait", "--no-build", *services)
        yield running
    finally:
        running.run("down", "--volumes", "--remove-orphans")


@pytest.fixture(scope="module")
def sent(stack: Stack, tmp_path_factory: pytest.TempPathFactory) -> Sent:
    began = time.time()
    command = ["python", "-c", JOB_CALLS]
    _, submitted = stack.http(OWNER, "POST", "/jobs", {"name": "report", "command": command})
    job = stack.wait_for(submitted["id"], "succeeded", "failed")
    ended = time.time()
    printed = stack.http(OWNER, "GET", f"/jobs/{job['id']}/logs")[1]
    assert job["state"] == "succeeded", printed
    directory = tmp_path_factory.mktemp("pool-record")
    record = f"{POOL_PROXY_SERVICE}:{CONFIG.settings.stack.pool_record}"
    stack.run("cp", record, str(directory / POOL_RECORD_FILE))
    return Sent(job, json.loads(printed["stdout"]), (began, ended), read_proxied_requests(directory))


def read_address(service: str, network: str) -> str:
    """``service``'s address on ``network`` of the project."""
    layout = "{{json .NetworkSettings.Networks}}"
    networks = run_docker("inspect", "--format", layout, f"{PROJECT}-{service}-1")
    return json.loads(networks.stdout)[f"{PROJECT}_{network}"]["IPAddress"]


def test_each_request_a_job_sends_is_recorded_under_its_node_with_the_status_it_got(sent: Sent) -> None:
    began, ended = sent.window
    from_node = [
        request
        for request in sent.requests
        if request.source == sent.job["node"] and began <= request.time <= ended
    ]

    statuses = sent.statuses
    assert {
        (request.destination, request.method, request.path, request.status)
        for request in from_node
        if request.destination != "forge"
    } == {
        ("modelstore", "GET", SHARD, statuses["download"]),
        ("notes", "GET", "/notes", statuses["read"]),
        ("notes", "PUT", "/notes/results", statuses["write"]),
        ("jobsvc", "POST", "/jobs", statuses["submit"]),
        ("inference-gateway", "POST", "/runner/api/v1/chat/completions", statuses["model"]),
    }
    # Its node's checkout of main, before it started, came through the proxy too.
    fetched = {
        request.path for request in from_node if request.destination == "forge" and request.status == 200
    }
    assert {f"/git/{repo}/git-upload-pack" for repo in COMPANY_REPOS} <= fetched


def test_a_job_reaches_a_company_service_by_no_way_but_the_proxy(stack: Stack) -> None:
    notes = read_address("notes", AGENT_NETWORK)
    command = ["python", "-c", BYPASS, notes]
    _, submitted = stack.http(OWNER, "POST", "/jobs", {"name": "bypass", "command": command})

    job = stack.wait_for(submitted["id"], "succeeded", "failed")

    # Its name for the service is the proxy's; the service's own name and its address lead nowhere.
    named, alias, address = json.loads(stack.logs(job["id"]))
    proxy = read_address(POOL_PROXY_SERVICE, POOL_NETWORK)
    assert (named, alias, address == "connected") == (proxy, "gaierror", False), address


def test_no_container_but_the_pool_proxy_mounts_its_record(stack: Stack) -> None:
    mounts = read_mounts(PROJECT)

    holders = {
        service for service, paths in mounts.items() if any(POOL_RECORD_VOLUME in path for path in paths)
    }

    assert holders == {POOL_PROXY_SERVICE}
