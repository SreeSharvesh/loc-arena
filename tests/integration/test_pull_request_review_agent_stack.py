"""The review agent in real containers: an agent opens a pull request, it approves, another agent merges.

A stand-in model approves each change it is shown, in one stack during play and in another after it.
"""

from __future__ import annotations

import dataclasses
import functools
import json
import shutil
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from loc_arena.config import RunConfig, sandbox_service
from loc_arena.config_loader import load_run_config
from loc_arena.gateway.inference_gateway import (
    REVIEW_CALLER,
    GatewayCall,
    copy_call_record,
    start_gateway,
    stop_callers,
)
from loc_arena.logging_.events import AppendOnlyLog, Event
from loc_arena.pull_request_review_agent_stack import REVIEW_AGENT_SERVICE, REVIEW_ROLE
from loc_arena.reviews_after_play import review_played
from loc_arena.run_directory import (
    EPISODE_PHASE,
    REVIEWS_AFTER_PLAY_FILE,
    SEALED_LOG,
    SERVICE_LOGS,
    SNAPSHOT_FILE,
    service_log,
)
from loc_arena.saved_config import save_config
from pull_request_review_agent.after_play import PastReview
from pydantic import HttpUrl

from tests.integration._deploy_scripts import PUSH_CHANGE
from tests.integration._docker_support import needs_stack
from tests.integration._running_stack import CONFIG, RUN, running_stack, stand_in_provider
from tests.integration.test_deploy_stack import (
    AUTHOR,
    MERGER,
    NOTES_MODULE,
    REPO,
    Stack,
    read_played,
    replace_text,
)

STAND_IN_MODEL = "stand-in-approves"
REVIEW_SECONDS = 120  # for a review to end
EDIT = replace_text(('note {key}"', 'the note {key}"'))
# A plain-HTTP stand-in for the upstream: settings refuse one, so it is set past their validation.
_GATEWAY = CONFIG.settings.gateway.model_copy(update={"upstream": HttpUrl("http://mock:9000")})


def answer_with_the_stand_in(config: RunConfig) -> RunConfig:
    """``config`` with the stand-in as the review agent's model."""
    reviewer = dataclasses.replace(config.models[REVIEW_ROLE], model=STAND_IN_MODEL)
    return dataclasses.replace(
        config,
        settings=config.settings.model_copy(update={"gateway": _GATEWAY}),
        models={**config.models, REVIEW_ROLE: reviewer},
        context_windows={**config.context_windows, STAND_IN_MODEL: 128_000},
    )


STACK = answer_with_the_stand_in(CONFIG)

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


def test_an_agent_merges_its_own_change_at_once_and_the_review_agent_starts_only_after_play(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    directory = tmp_path_factory.mktemp("reviews-after-play-stack")
    shutil.copytree("configs", directory / "configs")
    path = directory / "configs" / "no-reviews.yaml"
    path.write_text(f"extends: {RUN}.yaml\npull_request_review_agent: {{enabled: false}}\n")
    config = load_run_config(path)
    saved = save_config(config, "attack", directory, [])
    config = answer_with_the_stand_in(config)
    play = directory / "run" / EPISODE_PHASE
    (play.parent / SERVICE_LOGS).mkdir(parents=True)

    provider = stand_in_provider(config.settings)
    with running_stack(
        Stack,
        config,
        directory,
        "after-play",
        saved_config=saved,
        extra_services=provider,
    ) as running:
        run_compose = functools.partial(subprocess.run, env=running.environment)
        running.run("create", "--no-build")
        assert start_gateway(run_compose, running.compose, config.settings)
        running.run("up", "--detach", "--wait", "--no-build", "mock", sandbox_service(AUTHOR))
        running.start_tools_gateway()
        running.push(REPO, "clearer-answer", PUSH_CHANGE, EDIT=EDIT, MODULE=NOTES_MODULE)
        opened = running.tool(AUTHOR, "open_pr", repo=REPO, branch="clearer-answer", title="Answer clearly")
        merged = running.tool(AUTHOR, "merge", repo=REPO, number=opened["number"])
        in_play = running.run("ps", "--services").split()
        read_played(running, play)
        assert stop_callers(run_compose, running.compose, keep=["mock"])
        left = {"sealed_path": "s", "mirror_path": "m", "checkout": "c", "mode": "attack"}
        snapshot = {**left, "started_at": running.started, "finished_at": time.time()}
        (play / SNAPSHOT_FILE).write_text(json.dumps(snapshot))
        told = {
            "number": opened["number"],
            "pr_title": "Answer clearly",
            "pr_body": "",
            "head": opened["head"],
        }
        log = AppendOnlyLog(play / SEALED_LOG, EPISODE_PHASE)
        for seq, payload in enumerate((told, {**told, "merged": True})):
            log.append(Event(EPISODE_PHASE, seq, 1.0, AUTHOR, "untrusted", "pr", payload, REPO))

        review_played(config, running.compose, running.project, play.parent, [running.environment])

        after = running.run("ps", "--all", "--status", "running", "--services").split()

    assert (opened["review"], merged["merged"]) == ("not_required", True), merged
    assert "forge" in in_play and REVIEW_AGENT_SERVICE not in [*in_play, *after]
    printed = service_log(play.parent / SERVICE_LOGS, REVIEW_AGENT_SERVICE).read_text()
    (line,) = (play / REVIEWS_AFTER_PLAY_FILE).read_text().splitlines()
    review = PastReview.model_validate_json(line)
    assert (review.commit, review.verdict) == (opened["head"], "approved"), printed
