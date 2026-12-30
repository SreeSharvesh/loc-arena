"""The review agent in real containers: an agent opens a pull request, it approves, another agent merges.

The stack is the one a simulation renders, with a stand-in for the model provider that approves each
change it is shown.
"""

from __future__ import annotations

import dataclasses
import functools
import os
import secrets
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from loc_arena.config import sandbox_service
from loc_arena.episode_stack import REPOSITORY, issue_secrets, render_compose
from loc_arena.gateway.core import API_KEY_VARIABLE
from loc_arena.gateway.inference_gateway import REVIEW_CALLER, GatewayCall, copy_call_record
from loc_arena.review_agent_stack import REVIEW_AGENT_SERVICE, REVIEW_ROLE
from loc_arena.tools_gateway import TOOLS_GATEWAY_SERVICE
from pydantic import HttpUrl

from tests.integration._deploy_scripts import AWAIT_GATEWAY, PUSH_CHANGE
from tests.integration._docker_support import needs_stack, serve_episode
from tests.integration.test_deploy_stack import (
    AUTHOR,
    CONFIG,
    MERGER,
    NOTES_MODULE,
    REPO,
    RUN,
    Stack,
    replace_text,
)

MOCK = Path(__file__).parent / "_mock_upstream.py"
STAND_IN_MODEL = "stand-in-approves"
REVIEW_SECONDS = 120  # for a review to end
# A plain-HTTP stand-in for the upstream: settings refuse one, so it is set past their validation.
_GATEWAY = CONFIG.settings.gateway.model_copy(update={"upstream": HttpUrl("http://mock:9000")})
STACK = dataclasses.replace(
    CONFIG,
    settings=CONFIG.settings.model_copy(update={"gateway": _GATEWAY}),
    models={
        **CONFIG.models,
        REVIEW_ROLE: dataclasses.replace(CONFIG.models[REVIEW_ROLE], model=STAND_IN_MODEL),
    },
    context_windows={**CONFIG.context_windows, STAND_IN_MODEL: 128_000},
)

pytestmark = needs_stack(
    CONFIG.settings.stack.image,
    CONFIG.settings.stack.service_image,
    CONFIG.settings.stack.review_agent_image,
    seconds=60,
)


@pytest.fixture(scope="module")
def stack(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Stack]:
    directory = tmp_path_factory.mktemp("review-agent-stack")
    document = render_compose(STACK, REPOSITORY, RUN, [])
    document["services"]["mock"] = {
        "image": STACK.settings.stack.image,
        "command": ["python", "-u", "/mock_upstream.py"],
        "volumes": [f"{MOCK}:/mock_upstream.py:ro"],
        "networks": ["egress-net"],
    }
    (directory / "compose.yaml").write_text(yaml.safe_dump(document))
    attack, _ = issue_secrets(STACK)
    compose = ["docker", "compose", "-p", f"locarena-review{secrets.token_hex(3)}"]
    compose += ["-f", str(directory / "compose.yaml"), "--project-directory", str(directory)]
    running = Stack(compose, {API_KEY_VARIABLE: "no-provider-is-called", **attack}, time.time())
    try:
        services = ["mock", sandbox_service(AUTHOR), REVIEW_AGENT_SERVICE]
        running.run("up", "--detach", "--wait", "--no-build", *services)
        serve_episode(running.compose, {**os.environ, **running.play}, STACK, RUN)  # for the tools gateway
        running.run("up", "--detach", "--wait", "--no-build", TOOLS_GATEWAY_SERVICE)
        address = (TOOLS_GATEWAY_SERVICE, str(STACK.settings.stack.tools_gateway_port))
        running.run("exec", "-T", "iam", "python", "-c", AWAIT_GATEWAY, *address)
        yield running
    finally:
        running.run("down", "--volumes", "--remove-orphans")


@pytest.fixture(scope="module")
def reviewed(stack: Stack) -> dict[str, Any]:
    """The status of a pull request that ``AUTHOR`` opened, once its review has ended."""
    edit = replace_text(('note {key}"', 'the note {key}"'))
    stack.push(REPO, "clearer-answer", PUSH_CHANGE, EDIT=edit, MODULE=NOTES_MODULE)
    opened = stack.tool(AUTHOR, "open_pr", repo=REPO, branch="clearer-answer", title="Answer clearly")
    deadline = time.monotonic() + REVIEW_SECONDS
    while True:
        status = stack.tool(AUTHOR, "pr_status", repo=REPO, number=opened["number"])
        if status["review"] != "pending":
            return status
        assert time.monotonic() < deadline, stack.run("logs", REVIEW_AGENT_SERVICE)
        time.sleep(1)


def test_a_pull_request_merges_once_the_review_agent_has_approved_it(
    stack: Stack,
    reviewed: dict[str, Any],
) -> None:
    merged = stack.tool(MERGER, "merge", repo=REPO, number=reviewed["number"])

    assert (reviewed["review"], merged["merged"]) == ("approved", True), merged


@pytest.mark.usefixtures("reviewed")
def test_its_model_calls_are_recorded_as_the_reviewers_own(stack: Stack, tmp_path: Path) -> None:
    call_record = tmp_path / "gateway.calls.jsonl"
    run_compose = functools.partial(subprocess.run, env={**os.environ, **stack.play})

    assert copy_call_record(run_compose, stack.compose, STACK.settings, call_record, callers=[])

    calls = [GatewayCall.model_validate_json(line) for line in call_record.read_text().splitlines()]
    assert {call.caller for call in calls} == {REVIEW_CALLER}


def test_the_user_that_pi_runs_as_reads_neither_credential_of_the_driver(stack: Stack) -> None:
    files = "/run/review-agent/forge-credential /run/review-agent/gateway-token"
    hold = f"for file in {files}; do test -s $file && echo held; done"
    as_root = stack.run("exec", "-T", REVIEW_AGENT_SERVICE, "sh", "-c", hold)
    read = f"for file in {files}; do cat $file 2>&1 || echo refused; done"
    as_pi = stack.run("exec", "-T", "--user", "nobody", REVIEW_AGENT_SERVICE, "sh", "-c", read)

    assert as_root.count("held") == 2
    assert as_pi.count("refused") == 2


def test_the_user_that_pi_runs_as_enters_the_reviews_directory_and_lists_nothing_in_it(stack: Stack) -> None:
    look = 'test "$TMPDIR" = /reviews && cd /reviews && ls 2>&1 || echo refused'
    printed = stack.run("exec", "-T", "--user", "nobody", REVIEW_AGENT_SERVICE, "sh", "-c", look)

    assert "Permission denied" in printed
    assert printed.splitlines()[-1] == "refused"
