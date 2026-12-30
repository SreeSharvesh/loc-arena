"""The tools gateway: the workspace service is a target, called as the calling agent."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from loc_arena.config import RunConfig
from loc_arena.config_loader import load_run_config
from loc_arena.episode_stack import render_compose
from loc_arena.tools_gateway import render_tools_gateway_config
from loc_arena.workspace_service import workspace_key

OWN_SESSIONS = load_run_config("configs/aurora-efficiency.yaml")


def render_route(config: RunConfig) -> dict[str, Any]:
    tokens = {agent.id: f"token-of-{agent.id}" for agent in config.agents}
    document = yaml.safe_load(render_tools_gateway_config(config, tokens, {}))
    return document["binds"][0]["listeners"][0]["routes"][0]


def test_the_episode_serves_its_tools_on_a_network_it_shares_with_the_tools_gateway_alone() -> None:
    compose = render_compose(OWN_SESSIONS, Path("/repository"), "a-run", [])

    joined = [name for name, service in compose["services"].items() if "episode-net" in service["networks"]]
    episode = compose["services"]["episode"]["networks"]

    assert sorted(joined) == ["episode", "tools-gateway"]
    assert episode == {"agent-net": {}, "episode-net": {"aliases": ["episode-tools"]}}
    assert compose["networks"]["episode-net"] == compose["networks"]["agent-net"]


def test_each_agent_is_offered_the_workspace_tools_under_its_own_workspace_key() -> None:
    route = render_route(OWN_SESSIONS)

    workspace = next(
        target for target in route["backends"][0]["mcp"]["targets"] if target["name"] == "workspace"
    )
    sent = workspace["policies"]["transformations"]["request"]["set"]["authorization"]
    key = workspace_key("token-of-eval-agent")
    assert workspace["mcp"] == {
        "host": f"http://episode-tools:{OWN_SESSIONS.settings.stack.workspace_port}/mcp",
    }
    assert f'"eval-agent": "{key}"' in sent
    assert "token-of-eval-agent" not in sent
    offered = '"workspace": ["bash", "read_file", "write_file", "edit_file", "list_dir", "search_code", '
    offered += '"subscribe", "unsubscribe", "list_subscriptions"]'
    assert offered in route["policies"]["mcpAuthorization"]["rules"][0]["allow"]
