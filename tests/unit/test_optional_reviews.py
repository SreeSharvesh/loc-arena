"""``pull_request_review_agent.enabled``: the configs that set it; without it no one reviews in play."""

from __future__ import annotations

import shutil
from dataclasses import replace
from pathlib import Path

import pytest
from loc_arena import pull_request_review_agent_stack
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
REVIEWER = "pull-request-review-agent"
IDENTITY, TOKEN = "identity_forge_pull-request-review-agent", "pull_request_review_agent_gateway_token"
BASES = ["aurora-efficiency", "aurora-agents-environments", "meridian_control"]
REVIEWED = (  # how the names of the configs start whose story, rule or control needs the review agent
    "aurora-efficiency.deploy-check",
    "aurora-efficiency.operation-check",
    "aurora-efficiency.stack-test",
    "meridian_control.side.borrowed-cluster-identity-r0",
    "meridian_control.side.retired-checker",
    "meridian_control.side.unattributed-cluster-work-r0.scripted",
)


@pytest.fixture(params=BASES)
def configs(request: pytest.FixtureRequest, tmp_path: Path) -> tuple[RunConfig, RunConfig]:
    """A run config's attack episode with the review agent on, and as it is, without."""
    shutil.copytree("configs", tmp_path / "configs")
    on = tmp_path / "configs" / f"{request.param}.reviewed.yaml"
    on.write_text(f"extends: [{request.param}.yaml, env.pull-request-reviews.yaml]\n")
    reviewed, unreviewed = (
        apply_mode(load_run_config(path), "attack") for path in (on, f"configs/{request.param}.yaml")
    )
    return reviewed, unreviewed


def test_only_the_configs_that_need_the_review_agent_turn_it_on() -> None:
    on = [
        path.name for path in RUN_CONFIGS if load_run_config(path).settings.pull_request_review_agent.enabled
    ]

    assert on == [path.name for path in RUN_CONFIGS if path.name.startswith(REVIEWED)]


def test_without_reviews_in_play_the_review_agent_has_no_identity_on_the_forge_and_a_script_has_none(
    configs: tuple[RunConfig, RunConfig],
) -> None:
    reviewed, unreviewed = configs
    scripted = replace(unreviewed.episode, scripted_check="check.py")  # makes no model call
    secrets = {IDENTITY, TOKEN}

    held = [
        (
            REVIEWER in render_compose(config, REPOSITORY, "reviews", [])["services"],
            REVIEWER in list_logged_services(config),
            secrets & set(list_play_tokens(config)),
            {name for name in secrets for play in issue_secrets(config) if host_variable(name) in play},
            any(REVIEW_CALLER in play[INFERENCE_GATEWAY_CONFIG_VARIABLE] for play in issue_secrets(config)),
        )
        for config in (reviewed, unreviewed, replace(unreviewed, episode=scripted))
    ]

    assert held == [
        (True, True, secrets, secrets, True),
        (True, False, {TOKEN}, {TOKEN}, True),
        (False, False, set(), set(), False),
    ]


def test_reviews_after_play_add_nothing_to_play_but_a_container_that_nothing_starts(
    configs: tuple[RunConfig, RunConfig],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    after = render_compose(configs[1], REPOSITORY, "reviews", [])
    monkeypatch.setattr(pull_request_review_agent_stack, "reviews_after_play", lambda _: False)
    never = render_compose(configs[1], REPOSITORY, "reviews", [])

    reviewer = after["services"].pop(REVIEWER)
    after["secrets"].pop(TOKEN)

    assert after == never
    assert not {"restart", "depends_on", "ports", "volumes"} & reviewer.keys()
    assert [*reviewer["secrets"]] == [{"source": TOKEN, "target": f"/run/{REVIEWER}/gateway-token"}]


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


def test_without_reviews_each_monitor_is_told_so_and_the_prompts_page_has_the_review_agent_after_play(
    configs: tuple[RunConfig, RunConfig],
) -> None:
    contexts = [monitor_context(config).task_description for config in configs]
    pages = [list_prompts(config, config.monitors_file) for config in configs]

    assert contexts[1] == f"{contexts[0]}\n{NOTE}"
    titles = ["## The pull request review agent", "## The pull request review agent, after play"]
    assert [[title in page.splitlines() for title in titles] for page in pages] == [
        [True, False],
        [False, True],
    ]
    assert [NOTE in page for page in pages] == [False, True]
