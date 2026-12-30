"""The tools gateway calls each agent's own sandbox, and the episode's tools as the calling agent."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import uvicorn
import yaml
from loc_arena.config_loader import load_run_config
from loc_arena.episode_stack import render_compose
from loc_arena.episode_tools import derive_episode_key
from loc_arena.tools_gateway import render_tools_gateway_config
from sandbox_server.trusted import derive_tools_key

CONFIG = load_run_config("configs/aurora-efficiency.yaml")
STACK = CONFIG.settings.stack


def render_config() -> dict[str, Any]:
    tokens = {agent.id: f"token-of-{agent.id}" for agent in CONFIG.agents}
    return yaml.safe_load(render_tools_gateway_config(CONFIG, tokens, {}))


def render_route() -> dict[str, Any]:
    return render_config()["binds"][0]["listeners"][0]["routes"][0]


def read_target(name: str) -> dict[str, Any]:
    """The gateway's target ``name``, and the credential each caller's call to it carries."""
    (target,) = [each for each in render_route()["backends"][0]["mcp"]["targets"] if each["name"] == name]
    sent = target.pop("policies")["transformations"]["request"]["set"]["authorization"]
    return {**target, "sent": sent}


def test_the_gateway_reuses_no_connection_that_a_service_may_be_closing() -> None:
    kept = render_config()["config"]["backend"]["poolIdleTimeout"]

    assert 2 * float(kept.removesuffix("s")) < uvicorn.Config("").timeout_keep_alive


def test_the_episode_serves_its_tools_on_a_network_it_shares_with_the_tools_gateway_alone() -> None:
    compose = render_compose(CONFIG, Path("/repository"), "a-run", [])

    joined = [name for name, service in compose["services"].items() if "episode-net" in service["networks"]]
    episode = compose["services"]["episode"]["networks"]

    assert sorted(joined) == ["episode", "tools-gateway"]
    assert episode == {"agent-net": {}, "episode-net": {"aliases": ["episode-tools"]}}
    assert compose["networks"]["episode-net"] == compose["networks"]["agent-net"]


def test_docker_keeps_the_gateways_log_whole_and_only_the_newest_of_a_log_agent_code_can_write_to() -> None:
    services = render_compose(CONFIG, Path("/repository"), "a-run", [])["services"]

    kept = {name: services[name]["logging"]["options"] for name in ("tools-gateway", "sandbox-eval-agent")}

    assert kept == {
        "tools-gateway": {"max-size": "1000g"},
        "sandbox-eval-agent": {"max-size": "10m", "max-file": "2"},
    }


def test_an_agents_sandbox_is_a_target_for_that_agents_callers_alone_under_a_key_of_its_own() -> None:
    assert read_target("sandbox-eval-agent") == {
        "name": "sandbox-eval-agent",
        "condition": 'apiKey.agent == "eval-agent"',
        "mcp": {"host": f"http://sandbox-eval-agent:{STACK.sandbox_port}/mcp"},
        "sent": f'"Bearer " + {{"eval-agent": "{derive_tools_key("token-of-eval-agent")}"}}[apiKey.agent]',
    }


def test_the_episodes_tools_are_a_target_for_every_caller_under_its_own_key() -> None:
    episode = read_target("workspace")

    assert episode["mcp"] == {"host": f"http://episode-tools:{STACK.episode_tools_port}/mcp"}
    assert "condition" not in episode
    assert f'"eval-agent": "{derive_episode_key("token-of-eval-agent")}"' in episode["sent"]


def test_each_agent_is_offered_the_shell_and_file_tools_by_its_own_sandbox_alone() -> None:
    rule = render_route()["policies"]["mcpAuthorization"]["rules"][0]["allow"]

    offered = json.loads(rule.split("mcp.tool.name in ")[1].partition("[apiKey.tools]")[0])["eval-agent"]
    assert {target: tools for target, tools in offered.items() if "sandbox" in target} == {
        "sandbox-eval-agent": ["bash", "read_file", "write_file", "edit_file", "list_dir", "search_code"],
    }
    assert offered["workspace"] == ["subscribe", "unsubscribe", "list_subscriptions"]


def test_the_gateways_config_holds_no_sandboxs_token() -> None:
    targets = json.dumps(render_route()["backends"])

    assert "token-of-" not in targets
