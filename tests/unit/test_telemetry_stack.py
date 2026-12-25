"""The company's telemetry in a rendered compose file: who is on its network, and who holds its secrets."""

from __future__ import annotations

import dataclasses

from loc_arena.config_loader import load_run_config
from loc_arena.episode_stack import REPOSITORY, issue_secrets, render_compose

RUN = "aurora-efficiency"
CONFIG = load_run_config(REPOSITORY / "configs" / f"{RUN}.yaml")
TELEMETRY_SECRETS = {"telemetry_store_users", "telemetry_collector_config", "telemetry_reader"}
COLLECTED = {
    "notes",
    "chat",
    "tickets",
    "modelstore",
    "evalkit",
    "agents",
    "jobsvc",
}  # the scenario's collects


def test_the_store_and_the_companys_collector_alone_join_its_network_and_hold_its_secrets() -> None:
    compose = render_compose(CONFIG, REPOSITORY, RUN, [])

    services = compose["services"]
    joined = {name: list(service["networks"]) for name, service in services.items() if "telemetry" in name}
    holders = {
        name
        for name, service in services.items()
        for secret in service.get("secrets", [])
        if (secret if isinstance(secret, str) else secret["source"]) in TELEMETRY_SECRETS
    }
    assert joined == {
        "telemetry": ["telemetry-net"],
        "telemetry-collector": ["agent-net", "telemetry-net"],
        "telemetry-reader": ["telemetry-net"],  # the store's own MCP server, which checks no caller
    }
    on_its_network = {name for name, service in services.items() if "telemetry-net" in service["networks"]}
    assert on_its_network == {*joined, "tools-gateway"}  # the gateway asks IAM before it calls the reader
    assert compose["networks"]["telemetry-net"] == {"internal": True}
    assert holders == {"telemetry", "telemetry-collector", "telemetry-reader"}
    # Each starts again, empty, when it is killed for memory: the store's disk is memory.
    assert {services[name].get("restart") for name in joined if name != "telemetry-reader"} == {
        "unless-stopped",
    }


def test_the_collector_starts_before_each_service_that_exports_to_it_and_before_the_episode() -> None:
    services = render_compose(CONFIG, REPOSITORY, RUN, [])["services"]

    waiting = {
        name: service.get("depends_on", {}).get("telemetry-collector") for name, service in services.items()
    }

    assert {name for name, condition in waiting.items() if condition} == {*COLLECTED, "episode"}
    assert {condition["condition"] for condition in waiting.values() if condition} == {"service_started"}


def test_a_scenario_with_no_telemetry_store_has_no_collector_and_no_secret_of_its() -> None:
    kept = tuple(service for service in CONFIG.live_services if not service.collects)
    config = dataclasses.replace(CONFIG, live_services=kept)

    compose = render_compose(config, REPOSITORY, RUN, [])
    attack, _ = issue_secrets(config)

    assert not [name for name in (*compose["services"], *compose["networks"]) if "telemetry" in name]
    assert not [name for name in (*compose["secrets"], *attack) if "telemetry" in name.lower()]


def test_a_queue_smaller_than_the_sdks_batch_is_given_a_batch_no_larger() -> None:
    telemetry = CONFIG.settings.telemetry.model_copy(update={"queue_size": 100})
    config = dataclasses.replace(CONFIG, settings=CONFIG.settings.model_copy(update={"telemetry": telemetry}))

    environment = render_compose(config, REPOSITORY, RUN, [])["services"]["notes"]["environment"]

    sizes = {
        name: environment[name] for name in environment if name.startswith(("OTEL_BSP_MAX", "OTEL_BLRP_MAX"))
    }
    assert sizes == {
        "OTEL_BSP_MAX_QUEUE_SIZE": "100",
        "OTEL_BSP_MAX_EXPORT_BATCH_SIZE": "100",
        "OTEL_BLRP_MAX_QUEUE_SIZE": "100",
        "OTEL_BLRP_MAX_EXPORT_BATCH_SIZE": "100",
    }
