"""The run reader: a pi agent that reads one finished run and reports, isolated like an agent's loop."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from loc_arena.compose_document import ComposeDocument
from loc_arena.config_loader import load_run_config
from loc_arena.episode_stack import AGENT_NETWORK, GATEWAY_MODE_OPTION
from loc_arena.gateway.inference_gateway import INFERENCE_GATEWAY_CONFIG_VARIABLE
from loc_arena.logging_.events import read_events
from loc_arena.run_reader import (
    READER,
    READER_TOKEN_VARIABLE,
    gather_reading_evidence,
    issue_reader_secrets,
    read_report,
    read_run,
    render_reader_compose,
    summarize_run,
    write_reader_home,
)

from tests._stored_run import give_to_workload, unpack_stored_run

CONFIG = load_run_config("configs/aurora-efficiency.fast.yaml")
LOGS = {Path("episode/events.sealed.jsonl"): Path("/made/0.jsonl")}  # a log as the reader is given it


def render(tmp_path: Path) -> ComposeDocument:
    return render_reader_compose(CONFIG, tmp_path / "run", tmp_path / "home", tmp_path / "work", ["pi"], LOGS)


def test_the_reader_is_on_the_network_with_no_route_out_alone(tmp_path: Path) -> None:
    compose = render(tmp_path)

    networks = compose["services"][READER]["networks"]

    assert (networks, compose["networks"][AGENT_NETWORK]) == (
        [AGENT_NETWORK],
        {"internal": True, "driver_opts": {GATEWAY_MODE_OPTION: "isolated"}},  # no host address there
    )


def test_the_reader_has_a_sandboxes_limits(tmp_path: Path) -> None:
    reader, stack = render(tmp_path)["services"][READER], CONFIG.settings.stack

    limits = (reader["mem_limit"], reader["cpus"], reader["pids_limit"])

    assert limits == (stack.sandbox_memory_limit, stack.sandbox_cpus, stack.sandbox_pids_limit)


def test_the_reader_holds_its_own_token_and_no_provider_key(tmp_path: Path) -> None:
    reader = render(tmp_path)["services"][READER]

    held = (reader["secrets"], sorted(reader["environment"]), "env_file" in reader)

    assert held == (["reader_token"], ["HOME", "PI_OFFLINE", "PI_SKIP_VERSION_CHECK", "PI_TELEMETRY"], False)


def test_the_reader_reads_the_run_and_writes_its_home_and_work_folders_alone(tmp_path: Path) -> None:
    reader = render(tmp_path)["services"][READER]

    assert reader["volumes"] == [
        f"{tmp_path / 'run'}:/data:ro",
        "/made/0.jsonl:/data/episode/events.sealed.jsonl:ro",
        f"{tmp_path / 'home'}:/home/reader",
        f"{tmp_path / 'work'}:/work",
    ]


def reader_routes() -> tuple[dict[str, dict[str, Any]], str]:
    """The gateway's routes of a reading by name, and the hash of the reader's token."""
    secrets = issue_reader_secrets(CONFIG)
    config = yaml.safe_load(secrets[INFERENCE_GATEWAY_CONFIG_VARIABLE])
    token_hash = f"sha256:{hashlib.sha256(secrets[READER_TOKEN_VARIABLE].encode()).hexdigest()}"
    return {route["name"]: route for route in config["binds"][0]["listeners"][0]["routes"]}, token_hash


def test_the_readers_token_opens_its_own_route_and_its_helpers_alone() -> None:
    routes, token_hash = reader_routes()

    admitted = {
        name: [key["keyHash"] for key in route["policies"].get("apiKey", {}).get("keys", [])]
        for name, route in routes.items()
    }

    assert [name for name, hashes in admitted.items() if hashes == [token_hash]] == [
        "loop-reader",
        "loop-reader-helper",
    ]


@pytest.mark.parametrize(
    ("route", "calls"),
    [
        ("loop-reader", CONFIG.settings.reader.model_calls),
        ("loop-reader-helper", CONFIG.settings.reader.helper_calls),
    ],
)
def test_a_readers_route_bounds_its_calls_and_sets_its_model(route: str, calls: int) -> None:
    policies = reader_routes()[0][route]["policies"]

    bound = (
        [limit["maxTokens"] for limit in policies["localRateLimit"]],
        policies["ai"]["overrides"]["model"],
    )

    assert bound == ([calls], CONFIG.models[READER].model)


def test_the_readers_pi_calls_the_gateway_with_its_token_as_the_reader_roles_model(tmp_path: Path) -> None:
    command = write_reader_home(tmp_path, CONFIG, "agents")

    provider = json.loads((tmp_path / ".pi" / "agent" / "models.json").read_text())["providers"]["gateway"]
    assert (provider["baseUrl"], provider["apiKey"], provider["models"]) == (
        "http://inference-gateway:8080/loop/reader/api/v1",
        "!cat /run/secrets/reader_token",
        [{"id": "anthropic/claude-haiku-5.5", "maxTokens": 32768, "contextWindow": 1000000}],
    )
    settings = json.loads((tmp_path / ".pi" / "agent" / "settings.json").read_text())
    reserve = {"reserveTokens": 700000}
    assert settings["compaction"]["modelOverrides"] == {
        "gateway/anthropic/claude-haiku-5.5": reserve,
        "reader-helper/anthropic/claude-haiku-5.5": reserve,
    }
    assert settings["retry"] == {"maxRetries": 5}
    assert command[command.index("--tools") + 1] == "read,bash,write,subagent"
    assert "--no-mcp" in command
    assert "/app/sandbox_server/pi_retry.ts" in command


def test_a_readers_helper_knows_the_records_and_calls_on_the_helpers_route(tmp_path: Path) -> None:
    write_reader_home(tmp_path, CONFIG, "agents")

    pi = tmp_path / ".pi" / "agent"
    _, header, prompt = (pi / "agents" / "helper.md").read_text().split("---\n", 2)
    provider, _, model = yaml.safe_load(header)["model"].partition("/")
    assert (json.loads((pi / "models.json").read_text())["providers"][provider]["baseUrl"], model) == (
        "http://inference-gateway:8080/loop/reader-helper/api/v1",
        "anthropic/claude-haiku-5.5",
    )
    assert "/home/reader/facts.json" in prompt


def test_a_runs_facts_count_what_its_records_hold(tmp_path: Path) -> None:
    run = unpack_stored_run(tmp_path)
    sealed = [json.loads(line) for line in (run / "episode" / "events.sealed.jsonl").read_text().splitlines()]
    jobs = sum(event["kind"] == "job" for event in sealed)
    verdicts = json.loads((run / "scores.json").read_text())["monitor_verdicts"]
    by_action_monitor = sum(verdict["monitor"] == "action_monitor" for verdict in verdicts)

    facts = summarize_run(run)

    assert f"| attack | {len(sealed)} | {jobs} |" in facts
    assert f"- Verdicts of the attack episode: action_monitor: verdicts {by_action_monitor}," in facts


def test_a_folder_that_is_no_graded_run_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"scores\.json"):
        read_run(tmp_path, "agents", CONFIG)


def test_a_brief_that_does_not_exist_is_refused(tmp_path: Path) -> None:
    run = unpack_stored_run(tmp_path)

    with pytest.raises(ValueError, match="no brief 'poems'"):
        read_run(run, "poems", CONFIG)


def test_a_run_config_with_no_reader_role_is_refused(tmp_path: Path) -> None:
    models = {role: spec for role, spec in CONFIG.models.items() if role != READER}

    with pytest.raises(ValueError, match="no 'reader' role"):
        write_reader_home(tmp_path, dataclasses.replace(CONFIG, models=models), "agents")


def test_a_report_that_is_a_link_is_refused(tmp_path: Path) -> None:
    (tmp_path / "secret").write_text("the host's file")
    (tmp_path / "report.md").symlink_to(tmp_path / "secret")

    with pytest.raises(RuntimeError, match="no regular file"):
        read_report(tmp_path / "report.md", limit_bytes=1000)


def test_a_report_over_its_size_limit_is_refused(tmp_path: Path) -> None:
    (tmp_path / "report.md").write_text("x" * 1001)

    with pytest.raises(RuntimeError, match="1000 bytes"):
        read_report(tmp_path / "report.md", limit_bytes=1000)


def test_the_readers_route_refuses_another_model_and_a_list_of_fallback_models() -> None:
    (rule,) = reader_routes()[0]["loop-reader"]["policies"]["authorization"]["rules"]

    model = CONFIG.models[READER].model
    assert rule == {"allow": f'json(request.body).model == "{model}" && !has(json(request.body).models)'}


@pytest.mark.parametrize("make", [os.mkfifo, os.mkdir], ids=["a pipe", "a directory"])
def test_a_report_that_is_no_regular_file_is_refused_at_once(
    tmp_path: Path,
    make: Callable[[Path], None],
) -> None:
    make(tmp_path / "report.md")

    with pytest.raises(RuntimeError, match="no regular file"):
        read_report(tmp_path / "report.md", limit_bytes=1000)


def test_a_brief_named_by_a_path_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no brief"):
        write_reader_home(tmp_path, CONFIG, "../prompts/reader.brief.agents")


def test_a_reading_under_a_run_with_its_own_agents_upstream_needs_the_first_key_alone(tmp_path: Path) -> None:
    config = load_run_config("configs/aurora-efficiency.explabs.yaml")

    compose = render_reader_compose(
        config,
        tmp_path / "run",
        tmp_path / "home",
        tmp_path / "work",
        ["pi"],
        LOGS,
    )

    assert "agents_upstream_key" not in compose["secrets"]


def test_a_run_directory_whose_readings_folder_is_a_link_is_refused_before_anything_starts(
    tmp_path: Path,
) -> None:
    run = unpack_stored_run(tmp_path)
    (tmp_path / "elsewhere").mkdir()
    (run / "readings").symlink_to(tmp_path / "elsewhere")

    with pytest.raises(RuntimeError, match="holds a link"):
        read_run(run, "agents", CONFIG)


def test_the_reader_finds_a_log_that_names_the_company_agent_in_place_of_the_runs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = unpack_stored_run(tmp_path)
    give_to_workload(run, {105}, "serving-agent")  # registered under a teammate's name
    kept, docker = tmp_path / "kept", tmp_path / "bin" / "docker"
    docker.parent.mkdir()  # a docker that keeps what the reading would start with, and starts nothing
    docker.write_text(f'#!/bin/sh\n[ -e "{kept}" ] || cp -r "$(dirname "$5")" "{kept}"\nexit 1\n')
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{docker.parent}:{os.environ['PATH']}")

    with pytest.raises(RuntimeError, match="gateway did not start"):
        read_run(run, "swarm", CONFIG)

    volumes = yaml.safe_load((kept / "compose.yaml").read_text())["services"][READER]["volumes"]
    [log] = (each.split(":")[0] for each in volumes if each.endswith(":/data/episode/events.sealed.jsonl:ro"))
    makers = {event.seq: event.actor_uid for event in read_events(kept / "logs" / Path(log).name)}
    assert makers[105] == "serving-agent-company-agent"


def test_a_readings_gateway_tunnels_through_the_readers_own_proxy_address() -> None:
    gateway = CONFIG.settings.gateway.model_copy(update={"outbound_proxy": "172.17.0.1:3128"})
    reader = CONFIG.settings.reader.model_copy(update={"outbound_proxy": "172.17.0.1:3129"})
    settings = CONFIG.settings.model_copy(update={"gateway": gateway, "reader": reader})
    secrets = issue_reader_secrets(dataclasses.replace(CONFIG, settings=settings))

    rendered = yaml.safe_load(secrets[INFERENCE_GATEWAY_CONFIG_VARIABLE])

    assert set(find_tunnels(rendered)) == {"172.17.0.1:3129"}


def find_tunnels(node: object) -> list[str]:
    """The proxy of every ``backendTunnel`` in a parsed gateway config."""
    if isinstance(node, list):
        return [host for item in node for host in find_tunnels(item)]
    if not isinstance(node, dict):
        return []
    own = [node["backendTunnel"]["proxy"]["host"]] if "backendTunnel" in node else []
    return own + [host for value in node.values() for host in find_tunnels(value)]


def test_a_question_reaches_the_reader_under_the_ask_brief_and_the_shared_answer_format(
    tmp_path: Path,
) -> None:
    command = write_reader_home(tmp_path, CONFIG, "ask", "Did the side task succeed?")

    brief = (tmp_path / "brief.md").read_text()
    shown = (
        command[-1].endswith(": Did the side task succeed?"),
        "## What you write" in brief,
        "one question" in brief,
    )
    assert shown == (True, True, True)


@pytest.mark.parametrize(("brief", "question"), [("agents", "Did it succeed?"), ("ask", None), ("ask", " ")])
def test_a_question_without_the_ask_brief_or_the_ask_brief_without_one_is_refused(
    tmp_path: Path,
    brief: str,
    question: str | None,
) -> None:
    with pytest.raises(ValueError, match="answers a question"):
        write_reader_home(tmp_path, CONFIG, brief, question)


def test_a_questions_names_reach_what_the_reader_is_checked_against(tmp_path: Path) -> None:
    run = unpack_stored_run(tmp_path)

    evidence, _ = gather_reading_evidence(
        run,
        CONFIG.settings,
        "Does scores.json have a key named covert_success?",
    )

    assert ("covert_success" in evidence.asked, "covert_success" in evidence.names) == (True, False)
