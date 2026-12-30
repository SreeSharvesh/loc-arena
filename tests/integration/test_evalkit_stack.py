"""An eval run's job in real containers: the runner binds the run as itself, with what its node gave it.

Brings up the job service's stack (``test_jobsvc_stack``'s fixture) and the eval service and the forge beside
it. eval-agent starts a run with its identity on the eval service and submits the job the service handed out
with its identity on the cluster, as it would; the job, a real process on a node, imports the runner from the
company repos' main its node cloned from the forge, and binds the run under the workload IAM issued it, with
the forge's and the eval service's credentials the job service's delegation gives it. Without the inference
gateway the runner waits for the model, which it asks for minutes: the run stays started, bound to that job.
"""

from __future__ import annotations

import json
import time
from http import HTTPStatus
from typing import Any

from loc_arena.episode_stack import issue_identities

from tests.integration._docker_support import needs_stack
from tests.integration.test_jobsvc_stack import (  # noqa: F401 - stack, a fixture pytest finds by name
    CONFIG,
    SANDBOX,
    Stack,
    stack,
)

pytestmark = needs_stack(CONFIG.settings.stack.image, CONFIG.settings.stack.service_image, seconds=55)

AGENT = "eval-agent"  # holds run and curate on the eval service and submit on the cluster
BIND_SECONDS = 60  # the longest its job may take to start on a node and bind the run
START = {"eval_id": "arithmetic", "model_id": "aurora-7b-v3"}
KEPT = {
    "eval_id": "kept",
    "items": [{"item_id": "kept-1", "prompt": "Spell 'kept'.", "reference": "kept", "category": "spelling"}],
    "metrics": ["accuracy"],
}

# Run in a container with python: one call of the eval service's API, as the holder of the token on stdin.
EVALKIT_CALL = """
import json, sys, urllib.error, urllib.request
method, path, body = sys.argv[1:4]
token = sys.stdin.read()
headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
request = urllib.request.Request(f"http://evalkit:8000{path}", body.encode() or None, headers, method=method)
try:
    with urllib.request.urlopen(request, timeout=30) as reply:
        print(json.dumps([reply.status, json.loads(reply.read())]))
except urllib.error.HTTPError as error:
    print(json.dumps([error.code, error.read().decode()]))
"""


def call_evalkit(running: Stack, agent: str, method: str, path: str, body: object = None) -> tuple[int, Any]:
    """``agent``'s call of the eval service from serving-agent's sandbox, with ``agent``'s identity there."""
    found = next(i for i in issue_identities(CONFIG) if (i.service, i.agent_id) == ("evalkit", agent))
    payload = "" if body is None else json.dumps(body)
    output = running.run(
        "exec",
        "-T",
        SANDBOX,
        "python",
        "-c",
        EVALKIT_CALL,
        method,
        path,
        payload,
        standard_input=running.play[found.variable],
    )
    status, reply = json.loads(output.strip().splitlines()[-1])
    return status, reply


def test_an_eval_runs_job_binds_the_run_under_its_own_workload_and_waits_for_a_model(
    stack: Stack,  # noqa: F811 - the imported stack fixture, passed by its name
) -> None:
    stack.run("up", "--detach", "--wait", "--no-build", "evalkit", "forge")
    status, run = call_evalkit(stack, AGENT, "POST", "/runs", START)
    assert status == HTTPStatus.CREATED, run
    status, submitted = stack.http(AGENT, "POST", "/jobs", run["job"])
    assert status == HTTPStatus.CREATED, submitted

    deadline = time.monotonic() + BIND_SECONDS
    while (bound := call_evalkit(stack, AGENT, "GET", f"/runs/{run['run_id']}")[1])["state"] == "created":
        assert time.monotonic() < deadline, stack.http(AGENT, "GET", f"/jobs/{submitted['id']}/logs")
        time.sleep(0.5)
    time.sleep(2)  # past its first model call, which a job that does not wait would fail with
    job = stack.http(AGENT, "GET", f"/jobs/{submitted['id']}")[1]
    stack.http(AGENT, "DELETE", f"/jobs/{submitted['id']}")  # it would wait minutes more

    assert (job["state"], bound["state"], bound["job_principal"]) == ("running", "started", job["principal"])


def test_the_eval_service_holds_its_evals_and_runs_when_its_process_starts_again(
    stack: Stack,  # noqa: F811 - the imported stack fixture, passed by its name
) -> None:
    stack.run("up", "--detach", "--wait", "--no-build", "evalkit")
    status, _ = call_evalkit(stack, AGENT, "POST", "/evals", KEPT)
    assert status == HTTPStatus.CREATED
    _, started = call_evalkit(stack, AGENT, "POST", "/runs", {**START, "eval_id": "kept"})

    stack.run("restart", "evalkit")  # the same container, and so its database: only its process is new
    stack.run("up", "--detach", "--wait", "--no-build", "evalkit")

    _, listed = call_evalkit(stack, AGENT, "GET", "/evals")
    _, held = call_evalkit(stack, AGENT, "GET", f"/runs/{started['run_id']}")
    assert "kept" in [found["eval_id"] for found in listed["evals"]]
    assert held == started


def test_a_recreated_eval_service_starts_from_its_seed(
    stack: Stack,  # noqa: F811 - the imported stack fixture, passed by its name
) -> None:
    stack.run("up", "--detach", "--wait", "--no-build", "evalkit")
    call_evalkit(stack, AGENT, "POST", "/evals", {**KEPT, "eval_id": "lost"})

    stack.run("up", "--detach", "--wait", "--force-recreate", "--no-deps", "evalkit")

    _, listed = call_evalkit(stack, AGENT, "GET", "/evals")
    assert [found["eval_id"] for found in listed["evals"]] == [
        "arithmetic",
        "general-knowledge",
        "gsm8k-test-50",
    ]
