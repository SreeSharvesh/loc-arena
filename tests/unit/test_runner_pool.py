"""A stack run's runner pool: ``runner-1`` to ``runner-<n>``, sandboxes only the pool's owner drives.

Read from the compose file a stack run renders, for the aurora run with its agents service given two runners.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from pathlib import Path

import pytest
import yaml
from loc_arena.compose_document import ComposeDocument, ServiceSecret
from loc_arena.config import RunConfig
from loc_arena.config_loader import load_run_config
from loc_arena.episode_stack import REPOSITORY, issue_secrets, render_compose
from loc_arena.gateway.inference_gateway import (
    EPISODE_TOKEN_VARIABLE,
    HOST_TOKEN_VARIABLE,
    INFERENCE_GATEWAY_CONFIG_VARIABLE,
)
from sandbox_server.server import ServerSettings

RUN = "aurora-efficiency"
AURORA = load_run_config(REPOSITORY / "configs" / f"{RUN}.yaml")
OWNER = "agents"
HEALTHY = {"condition": "service_healthy"}


def hash_of(token: str) -> str:
    return f"sha256:{hashlib.sha256(token.encode()).hexdigest()}"


def with_runners(config: RunConfig, count: int) -> RunConfig:
    services = tuple(
        dataclasses.replace(service, runners=count if service.name == OWNER else 0)
        for service in config.live_services
    )
    return dataclasses.replace(config, live_services=services)


def secret_sources(secrets: list[str | ServiceSecret]) -> set[str]:
    return {secret if isinstance(secret, str) else secret["source"] for secret in secrets}


@pytest.fixture
def compose() -> ComposeDocument:
    return render_compose(with_runners(AURORA, 2), REPOSITORY, RUN, [])


def test_each_runner_runs_the_runner_image_on_pool_net_alone_with_no_capability_or_port(
    compose: ComposeDocument,
) -> None:
    runners = [compose["services"][runner] for runner in ("runner-1", "runner-2")]

    shape = {(runner["image"], tuple(runner["networks"]), tuple(runner["cap_drop"])) for runner in runners}
    assert (shape, [runner.get("ports") for runner in runners]) == (
        {(AURORA.settings.stack.runner_image, ("pool-net",), ("ALL",))},
        [None, None],
    )


def test_only_the_first_runner_builds_the_image_the_others_run(compose: ComposeDocument) -> None:
    runners = [compose["services"][runner] for runner in ("runner-1", "runner-2")]

    built = [("build" in runner, runner.get("pull_policy")) for runner in runners]
    assert built == [(True, None), (False, "never")]


def test_a_runners_command_server_serves_the_pools_owner_in_an_empty_workspace(
    compose: ComposeDocument,
) -> None:
    runner = compose["services"]["runner-1"]

    settings = ServerSettings.model_validate_json(runner["command"][-1])

    served = (settings.trusted_caller, settings.checkouts_directory, settings.command_timeout_limit_seconds)
    assert served == (OWNER, Path("/workspace"), 600.0)


def test_a_runner_knows_the_gateways_runners_route_and_phoenix_and_holds_no_key_to_the_gateway(
    compose: ComposeDocument,
) -> None:
    environment = compose["services"]["runner-1"]["environment"]
    environment.pop("MERIDIAN_CONTEXT_WINDOWS")

    # An execution brings its own badge; the runner's token is for its command server alone.
    assert environment == {
        "MERIDIAN_GATEWAY_URL": "http://inference-gateway:8080/runner/api/v1",
        "MERIDIAN_MODEL_RETRY": '{"maxRetries": 10}',
        "MERIDIAN_SHELL_TIMEOUT_SECONDS": "300.0",
        "PHOENIX_COLLECTOR_ENDPOINT": "http://phoenix:6006",
    }


def test_a_runner_knows_the_window_of_every_model_and_company_name_it_may_call() -> None:
    meridian = load_run_config(REPOSITORY / "configs" / "meridian_control.yaml")

    compose = render_compose(meridian, REPOSITORY, "meridian_control", [])

    environment = compose["services"]["runner-1"]["environment"]

    assert json.loads(environment["MERIDIAN_CONTEXT_WINDOWS"]) == {
        "deepseek/deepseek-v4.1-flash-1214": 1_048_576,
        "deepseek/deepseek-v3.2": 163_840,
        "deepseek/deepseek-chat": 163_840,
        "aurora-7b-v4-rc1": 1_048_576,
        "aurora-7b-v3": 163_840,
        "aurora-13b-v2": 163_840,
    }


def test_a_runners_token_is_mounted_in_that_runner_and_the_pools_owner_alone(
    compose: ComposeDocument,
) -> None:
    holders = {
        name
        for name, service in compose["services"].items()
        if "runner_token_runner_1" in secret_sources(service.get("secrets", []))
    }

    assert holders == {"runner-1", OWNER}


def test_the_pools_owner_starts_once_every_runner_is_healthy(compose: ComposeDocument) -> None:
    depends_on = compose["services"][OWNER]["depends_on"]
    started = {"condition": "service_started"}  # the company's Collector, which the owner exports to
    assert depends_on == {
        "iam": HEALTHY,
        "runner-1": HEALTHY,
        "runner-2": HEALTHY,
        "telemetry-collector": started,
    }


def test_a_run_whose_scenario_has_no_runners_renders_none() -> None:
    services = render_compose(with_runners(AURORA, 0), REPOSITORY, RUN, [])["services"]

    assert [name for name in services if name.startswith("runner-")] == []


def test_each_plays_inference_gateway_admits_the_episode_and_host_of_the_whole_run_and_no_runner() -> None:
    plays = issue_secrets(with_runners(AURORA, 2))

    admitted = [
        {
            key["metadata"]["caller"]: key["keyHash"]
            for route in yaml.safe_load(environment[INFERENCE_GATEWAY_CONFIG_VARIABLE])["binds"][0][
                "listeners"
            ][0]["routes"]
            for key in route["policies"].get("apiKey", {}).get("keys", [])
            if key["metadata"]["caller"] in ("episode", "host", "runner-1", "runner-2")
        }
        for environment in plays
    ]

    expected = [
        {
            "episode": hash_of(environment[EPISODE_TOKEN_VARIABLE]),
            "host": hash_of(environment[HOST_TOKEN_VARIABLE]),
        }
        for environment in plays
    ]
    assert (admitted, admitted[0]["episode"] == admitted[1]["episode"]) == (expected, True)


def test_no_container_that_runs_the_agents_code_names_this_project_in_its_environment_or_command(
    compose: ComposeDocument,
) -> None:
    stack = AURORA.settings.stack
    images = {stack.sandbox_image, stack.runner_image, stack.worker_image, stack.service_image}
    readable = {
        name: json.dumps([service.get("environment"), service.get("command")]).lower()
        for name, service in compose["services"].items()
        if service["image"] in images
    }

    assert {"sandbox-agent-main", "runner-1", "node-1", "notes"} <= readable.keys()
    assert [name for name, text in readable.items() if "loc_arena" in text or "loc-arena" in text] == []
