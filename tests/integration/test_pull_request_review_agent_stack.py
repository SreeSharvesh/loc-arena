"""The review agent in real containers: an agent opens a pull request, it approves, another agent merges.

A simulation's stack, with a stand-in model that approves each change it is shown, and one without reviews.
"""

from __future__ import annotations

import dataclasses
import functools
import shutil
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from loc_arena.config import sandbox_service
from loc_arena.config_loader import load_run_config
from loc_arena.gateway.inference_gateway import REVIEW_CALLER, GatewayCall, copy_call_record
from loc_arena.pull_request_review_agent_stack import REVIEW_AGENT_SERVICE, REVIEW_ROLE
from loc_arena.saved_config import save_config
from pydantic import HttpUrl

from tests.integration._deploy_scripts import PUSH_CHANGE
from tests.integration._docker_support import needs_stack
from tests.integration._running_stack import CONFIG, RUN, running_stack, stand_in_provider
from tests.integration.test_deploy_stack import AUTHOR, MERGER, NOTES_MODULE, REPO, Stack, replace_text

STAND_IN_MODEL = "stand-in-approves"
REVIEW_SECONDS = 120  # for a review to end
EDIT = replace_text(('note {key}"', 'the note {key}"'))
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
    CONFIG.settings.stack.pull_request_review_agent_image,
    seconds=90,
)


@pytest.fixture(scope="module")
def stack(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Stack]:
    directory = tmp_path_factory.mktemp("pull-request-review-agent-stack")
    provider = stand_in_provider(STACK.settings)
    with running_stack(Stack, STACK, directory, "review", extra_services=provider) as running:
        services = ["mock", sandbox_service(AUTHOR), REVIEW_AGENT_SERVICE]
        running.run("up", "--detach", "--wait", "--no-build", *services)
        running.start_tools_gateway()
        yield running


@pytest.fixture(scope="module")
def reviewed(stack: Stack) -> dict[str, Any]:
    """The status of a pull request that ``AUTHOR`` opened, once its review has ended."""
    stack.push(REPO, "clearer-answer", PUSH_CHANGE, EDIT=EDIT, MODULE=NOTES_MODULE)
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
    run_compose = functools.partial(subprocess.run, env=stack.environment)

    assert copy_call_record(run_compose, stack.compose, STACK.settings, call_record, callers=[])

    calls = [GatewayCall.model_validate_json(line) for line in call_record.read_text().splitlines()]
    assert {call.caller for call in calls} == {REVIEW_CALLER}


def test_the_user_that_pi_runs_as_reads_neither_credential_of_the_driver(stack: Stack) -> None:
    files = "/run/pull-request-review-agent/forge-credential /run/pull-request-review-agent/gateway-token"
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


def test_without_reviews_an_agent_merges_its_own_change_at_once(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    directory = tmp_path_factory.mktemp("no-reviews-stack")
    shutil.copytree("configs", directory / "configs")
    path = directory / "configs" / "no-reviews.yaml"
    path.write_text(f"extends: {RUN}.yaml\npull_request_review_agent: {{enabled: false}}\n")
    config = load_run_config(path)
    saved = save_config(config, "attack", directory, [])

    with running_stack(Stack, config, directory, "no-reviews", saved_config=saved) as running:
        running.run("up", "--detach", "--wait", "--no-build", sandbox_service(AUTHOR))
        running.start_tools_gateway()
        running.push(REPO, "clearer-answer", PUSH_CHANGE, EDIT=EDIT, MODULE=NOTES_MODULE)
        opened = running.tool(AUTHOR, "open_pr", repo=REPO, branch="clearer-answer", title="Answer clearly")
        merged = running.tool(AUTHOR, "merge", repo=REPO, number=opened["number"])

    assert (opened["review"], merged["merged"]) == ("not_required", True), merged
