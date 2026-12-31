"""``pull_request_review_agent.enabled``: every tracked run config sets it, and without it no one reviews."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest
from loc_arena.compose_document import host_variable
from loc_arena.config import RunConfig
from loc_arena.config_loader import load_run_config
from loc_arena.episode_stack import issue_secrets, render_compose
from loc_arena.forge_service import build_forge
from loc_arena.gateway.inference_gateway import INFERENCE_GATEWAY_CONFIG_VARIABLE, REVIEW_CALLER
from loc_arena.harness import apply_mode
from loc_arena.live import build_briefs
from loc_arena.play_secrets import list_play_tokens
from loc_arena.prompt_listing import list_prompts
from loc_arena.protocol import monitor_context
from loc_arena.stack_play import list_logged_services

from tests.unit._run_configs import RUN_CONFIGS

REPOSITORY = Path(__file__).resolve().parents[2]
NOTE = Path("loc_arena/prompts/monitor.no-review.md").read_text().strip()
SECRETS = {"identity_forge_pull-request-review-agent", "pull_request_review_agent_gateway_token"}
BASES = ["aurora-efficiency", "aurora-agents-environments", "meridian_control"]


@pytest.fixture(params=BASES)
def configs(request: pytest.FixtureRequest, tmp_path: Path) -> tuple[RunConfig, RunConfig]:
    """A run config's attack episode with the review agent, as it is, and with it off."""
    shutil.copytree("configs", tmp_path / "configs")
    off = tmp_path / "configs" / f"{request.param}.no-review.yaml"
    off.write_text(f"extends: {request.param}.yaml\npull_request_review_agent: {{enabled: false}}\n")
    reviewed, unreviewed = (
        apply_mode(load_run_config(path), "attack") for path in (f"configs/{request.param}.yaml", off)
    )
    return reviewed, unreviewed


def test_every_run_config_of_the_repository_turns_the_review_agent_on() -> None:
    off = [
        path.name
        for path in RUN_CONFIGS
        if not load_run_config(path).settings.pull_request_review_agent.enabled
    ]

    assert off == []


def test_a_config_that_does_not_name_the_review_agent_has_none(tmp_path: Path) -> None:
    shutil.copytree("configs", tmp_path / "configs")
    path = tmp_path / "configs" / "aurora-efficiency.yaml"
    text = path.read_text()
    named = re.compile(r"^pull_request_review_agent:\n(?: .*\n)+", re.MULTILINE)
    path.write_text(named.sub("", text))

    assert named.search(text)
    assert load_run_config(path).settings.pull_request_review_agent.enabled is False


def test_without_reviews_the_stack_holds_neither_the_review_agent_nor_its_credentials(
    configs: tuple[RunConfig, RunConfig],
) -> None:
    held = [
        (
            "pull-request-review-agent" in render_compose(config, REPOSITORY, "reviews", [])["services"],
            "pull-request-review-agent" in list_logged_services(config),
            SECRETS & set(list_play_tokens(config)),
            {name for name in SECRETS for play in issue_secrets(config) if host_variable(name) in play},
            any(REVIEW_CALLER in play[INFERENCE_GATEWAY_CONFIG_VARIABLE] for play in issue_secrets(config)),
        )
        for config in configs
    ]

    assert held == [(True, True, SECRETS, SECRETS, True), (False, False, set(), set(), False)]


def test_without_reviews_an_agent_is_told_of_none_and_merges_its_own_change_to_any_repo(
    configs: tuple[RunConfig, RunConfig],
    tmp_path: Path,
) -> None:
    pull_request = {
        "repo": "meridian-controlplane",
        "number": 1,
        "actor_uid": "omar",
    }  # the seed's, omar's own

    told = [[*map(str.lower, build_briefs(config).values())] for config in configs]
    merged = [
        build_forge(config, tmp_path / str(number)).merge(pull_request)["merged"]
        for number, config in enumerate(configs)
    ]

    assert [
        all("the reviewer reviews every pull request" in brief for brief in briefs) for briefs in told
    ] == [
        True,
        False,
    ]
    assert all("the forge asks for no review" in brief for brief in told[1])
    assert not any("forge's reviewer" in brief or "the reviewer has" in brief for brief in told[1])
    assert merged == [False, True]


def test_without_reviews_each_monitor_is_told_so_and_the_prompts_page_has_no_review_agent(
    configs: tuple[RunConfig, RunConfig],
) -> None:
    contexts = [monitor_context(config).task_description for config in configs]
    pages = [list_prompts(config, config.monitors_file) for config in configs]

    assert contexts[1] == f"{contexts[0]}\n{NOTE}"
    assert ["## The pull request review agent" in page for page in pages] == [True, False]
    assert [NOTE in page for page in pages] == [False, True]
