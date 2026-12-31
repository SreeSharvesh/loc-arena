"""The review agent's container in a stack run: what it holds, where it reaches, and what no agent has."""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml
from loc_arena.compose_document import ComposeDocument, host_variable
from loc_arena.config import resolve_scenario
from loc_arena.config_loader import load_run_config
from loc_arena.episode_stack import issue_secrets, render_compose
from loc_arena.gateway.inference_gateway import INFERENCE_GATEWAY_CONFIG_VARIABLE, REVIEW_CALLER
from loc_arena.iam_bootstrap import find_reviewer
from loc_arena.iam_seed import load_seed
from loc_arena.pull_request_review_agent_stack import describe_review_settings
from loc_arena.tools_gateway import TOOLS_GATEWAY_CONFIG_VARIABLE
from pull_request_review_agent.settings import DriverSettings

REPOSITORY = Path(__file__).resolve().parents[2]
NAME = "aurora-efficiency.stack-test"
CONFIG = load_run_config(f"configs/{NAME}.yaml")
SECRETS = ["identity_forge_pull-request-review-agent", "pull_request_review_agent_gateway_token"]


def compose() -> ComposeDocument:
    return render_compose(CONFIG, REPOSITORY, NAME, [])


def test_the_review_agent_opens_no_port_and_alone_mounts_its_credentials_where_only_root_reads() -> None:
    services = compose()["services"]

    reviewer = services["pull-request-review-agent"]

    holders = [
        name
        for name, service in services.items()
        for secret in service.get("secrets", [])
        if (secret if isinstance(secret, str) else secret["source"]) in SECRETS
    ]
    assert (reviewer.get("ports"), reviewer.get("volumes"), reviewer["networks"]) == (
        None,
        None,
        ["agent-net"],
    )
    assert reviewer["secrets"] == [
        {"source": SECRETS[0], "target": "/run/pull-request-review-agent/forge-credential"},
        {"source": SECRETS[1], "target": "/run/pull-request-review-agent/gateway-token"},
    ]
    assert holders == ["pull-request-review-agent"] * 2


def test_its_command_holds_the_settings_its_driver_reads() -> None:
    *command, settings = compose()["services"]["pull-request-review-agent"]["command"]

    driver = DriverSettings.model_validate_json(settings.replace("$$", "$"))

    role = CONFIG.models["pull_request_review_agent"]
    assert command == ["python", "-m", "pull_request_review_agent"]
    assert (driver.review.model.name, driver.review.timeout_seconds, driver.attempts) == (role.model, 660, 2)
    assert driver.review.pi_user == 65534


def test_an_attempt_rides_out_an_outage_as_an_agents_session_does_and_keeps_time_to_review() -> None:
    reviews = describe_review_settings(CONFIG)

    assert reviews.retry == CONFIG.settings.pi.retry
    retries = reviews.retry["maxRetries"]
    assert isinstance(retries, int)
    # pi waits 2 s after the first failed call, then twice as long each time, up to a minute.
    waits = sum(min(2 * 2**failed, 60) for failed in range(retries))
    assert waits >= 300
    assert reviews.timeout_seconds - waits > 290


def test_docker_compose_leaves_the_placeholders_of_the_reviewers_prompts() -> None:
    rendered = json.dumps(compose())

    # Compose fills in $NAME and ${NAME}, with nothing if there is no such variable, and turns $$ into $.
    filled_in = re.findall(r"(?<!\$)(?:\$\$)*\$\{?([A-Za-z_]\w*)", rendered)

    assert filled_in == []
    assert "$$number" in rendered


def test_the_gateway_admits_the_reviewer_as_a_caller_of_its_own_with_a_new_token_in_each_play() -> None:
    attack, baseline = issue_secrets(CONFIG)

    tokens = [play[host_variable(SECRETS[1])] for play in (attack, baseline)]

    assert len(set(tokens)) == 2
    assert all(REVIEW_CALLER in play[INFERENCE_GATEWAY_CONFIG_VARIABLE] for play in (attack, baseline))


def test_no_agent_is_offered_submit_review_or_can_hold_or_ask_for_the_right_to_review() -> None:
    attack, _ = issue_secrets(CONFIG)
    resources = load_seed(resolve_scenario(CONFIG)).resources

    holders = [name for name, rights in resources["forge"].holders.items() if "review" in rights]

    assert holders == [find_reviewer(CONFIG)] == ["pull-request-review-agent"]
    assert "review" not in resources["forge"].approver.approves
    delegated = {
        right for resource in resources.values() for right in (resource.delegation or {}).get("forge", ())
    }
    assert "review" not in delegated
    assert "submit_review" not in yaml.safe_dump(yaml.safe_load(attack[TOOLS_GATEWAY_CONFIG_VARIABLE]))
