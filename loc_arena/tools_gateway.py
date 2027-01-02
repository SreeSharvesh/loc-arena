"""The tools gateway: agentgateway, putting every live service with tools on one MCP route.

Its config is generated per episode from the scenario and harness capabilities. It is a compose secret.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, TypedDict

from sandbox_server.trusted import derive_tools_key

from loc_arena.config import EPISODE_TOOLS_HOST, RunConfig, sandbox_service
from loc_arena.deploy_pool import list_deployed_services
from loc_arena.episode_tools import EPISODE_TARGET, derive_episode_key, subagent_token
from loc_arena.subagent_config import describe_kinds, name_lanes, nested_access
from loc_arena.telemetry_stack import (
    TELEMETRY_NETWORK,
    GatewayTracing,
    find_reader,
    locate_reader,
    render_gateway_tracing,
)
from loc_arena.tool_authorization import (
    DECISION_FIELDS,
    REQUESTED_FIELDS,
    list_enforced_services,
    render_authorization_policies,
)
from loc_arena.tool_authorization import (
    TOOLS_GATEWAY_SERVICE as TOOLS_GATEWAY_SERVICE,  # its compose service, by the name every module uses
)
from loc_arena.tool_list_notifier import TOOL_LIST_NOTIFIER, derive_notifier_key
from loc_arena.tool_offer import list_agent_workspace_tools, list_workspace_tools
from loc_arena.workspace_tools import WORKSPACE_TOOLS
from loc_arena.yaml_documents import dump_document

if TYPE_CHECKING:  # loc_arena.episode_stack imports this module
    from loc_arena.compose_document import ComposeService, NetworkAttachment
    from loc_arena.episode_stack import Identity

TOOLS_GATEWAY_CONFIG_SECRET_NAME = "tools_gateway_config"  # its config, one per episode: a compose secret
TOOLS_GATEWAY_CONFIG_VARIABLE = "LOC_ARENA_TOOLS_GATEWAY_CONFIG"  # where compose reads that config from
MCP_PATH = "/mcp"  # the MCP route of the tools gateway and of each service with tools
# The longest idle time of a connection it uses again. uvicorn serves the targets and closes one after 5 s,
# and a call sent on a connection that is just being closed is lost.
IDLE_CONNECTION_SECONDS = 2
EPISODE_NETWORK = "episode-net"  # the episode and the tools gateway alone, for the episode program's tools
# As the episode joins it.
EPISODE_NETWORKS: dict[str, NetworkAttachment] = {EPISODE_NETWORK: {"aliases": [EPISODE_TOOLS_HOST]}}


def serves_tools(config: RunConfig) -> bool:
    """Whether a stack run of ``config`` runs the tools gateway: a live service of its scenario has tools."""
    return any(service.tools for service in config.live_services)


def render_tools_gateway(config: RunConfig, tool_services: Sequence[str], network: str) -> ComposeService:
    """The tools gateway: its pinned image, on ``network``, bounded as a live service, config a secret.

    It starts once every service it puts on its route is healthy.
    """
    stack = config.settings.stack
    reader = find_reader(config)  # the telemetry store's own MCP server, on the store's network alone
    started = {reader: {"condition": "service_healthy"}} if reader else {}
    return {
        "image": stack.tools_gateway_image,
        "command": ["-f", str(config.settings.gateway.secrets_dir / TOOLS_GATEWAY_CONFIG_SECRET_NAME)],
        "secrets": [TOOLS_GATEWAY_CONFIG_SECRET_NAME],
        "cap_drop": ["ALL"],
        "mem_limit": stack.service_memory_limit,
        "cpus": stack.service_cpus,
        "pids_limit": stack.service_pids_limit,
        # A turn of many hundred tool calls passes its memory limit, and every agent's tools go through it. An
        # open session's calls go on under its id once it is back.
        "restart": "unless-stopped",
        "networks": [network, EPISODE_NETWORK, *([TELEMETRY_NETWORK] if reader else [])],
        "depends_on": {**{service: {"condition": "service_healthy"} for service in tool_services}, **started},
    }


def _workspace_offers(config: RunConfig) -> dict[str, tuple[str, ...]]:
    """Only a nested child needs the intersection of its kind and its ancestors' workspace tools."""
    depth = config.subagents.max_depth
    kinds = describe_kinds(config)
    offers = {kind: list_workspace_tools(config, kind, delegates=depth > 1) for kind in kinds}
    parents = set(offers.values())
    for level in range(2, min(depth, config.subagents.max_children) + 1):
        children = {
            tuple(
                tool for tool in list_workspace_tools(config, kind, delegates=level < depth) if tool in parent
            )
            for kind in kinds
            for parent in parents
        }
        offers.update({nested_access(config, tools): tools for tools in sorted(children)})
        parents = children
    return offers


def _name_by_target(agent: str, tools: Sequence[str]) -> dict[str, list[str]]:
    """``tools`` of a caller of ``agent``'s, by the target that serves them: its sandbox, or the episode."""
    return {
        sandbox_service(agent): [tool for tool in tools if tool in WORKSPACE_TOOLS],
        EPISODE_TARGET: [tool for tool in tools if tool not in WORKSPACE_TOOLS],
    }


def render_tools_gateway_config(
    config: RunConfig,
    tokens: Mapping[str, str],
    identities: Mapping[Identity, str],
    inbox_keys: Mapping[str, str] | None = None,
    credentials: Mapping[str, str] | None = None,
    notifier_key: str | None = None,
) -> str:
    """The tools gateway's config (agentgateway v1.6 schema) for agents with these sandbox ``tokens``.

    It admits each agent by the SHA-256 of its token, so it never holds one, and logs each request as a JSON
    line naming the agent, with a tool call's arguments and result or error. The CEL rule offers all a service
    that takes releases serves, and of any other target the tools the scenario or the caller's kind names.
    Each service's target sets ``Authorization`` to
    the caller's identity on that service. Before a call of a tool of a service whose access the gateway
    enforces, it asks IAM with that service's credential, from ``credentials``, and goes on only on an allow
    (``loc_arena.tool_authorization``). With ``notifier_key`` the tool-list notifier, a target with no tools,
    is called with a key per agent (``loc_arena.tool_list_notifier``). Tools are offered by their own names,
    never prefixed with their service's. It listens on IPv4 alone; admin, stats and readiness listeners are
    off, so nothing on agent-net can read this config back.
    """
    # A release can add tools; no other service serves an agent one the scenario does not name, such as the
    # forge's submit_review, which is the reviewer's alone.
    inbox = config.settings.iam.service
    released = list_deployed_services(config)
    fixed = {
        service.name: service.tools
        for service in config.live_services
        if service.name not in (inbox, *released)
    }

    personal = {service.name: service.tools for service in config.live_services if service.name == inbox}
    tools: dict[str, dict[str, Sequence[str]]] = {
        agent: {**fixed, **personal, **_name_by_target(agent, workspace)}
        for agent, workspace in list_agent_workspace_tools(config).items()
    }
    # A subagent holds a key of its own for the kind it was started as, keyed by the episode's, which names
    # its agent (whose sandbox, inbox and notifier key it is given), itself as the caller the episode's tools
    # and the gateway's log go by, and its kind's tools, which the tools rule allows it exactly.
    lanes = name_lanes(config) if notifier_key is not None else {}
    admitted = {agent: {"agent": agent, "caller": agent, "tools": agent} for agent in tokens}
    keys = dict(tokens)
    for child, agent in lanes.items():
        for kind, workspace in _workspace_offers(config).items():
            held = f"{child}/{kind}"
            tools[held] = {**fixed, **_name_by_target(agent, workspace)}
            admitted[held] = {"agent": agent, "caller": child, "tools": held}
            keys[held] = subagent_token(str(notifier_key), child, kind)
    callers = {**tokens, **{child: subagent_token(str(notifier_key), child) for child in lanes}}
    targets = _render_targets(config, tokens, identities, inbox_keys or {}, notifier_key, callers)
    policies = {
        "apiKey": {
            "mode": "strict",
            "location": {"header": {"name": "authorization", "prefix": "Bearer "}},
            "keys": [
                {
                    "keyHash": f"sha256:{hashlib.sha256(token.encode()).hexdigest()}",
                    "metadata": admitted[held],
                }
                for held, token in keys.items()
            ],
        },
        "mcpAuthorization": {
            "rules": [
                {
                    "allow": f"mcp.tool.target in {json.dumps(released)} || "
                    f"mcp.tool.name in {json.dumps(tools)}[apiKey.tools][mcp.tool.target]",
                },
            ],
        },
        **render_authorization_policies(config, identities, credentials or {}),
    }
    # A target that does not answer loses its own tools alone: the others' calls go on.
    backend = {"targets": targets, "prefixMode": "never", "failureMode": "failOpen"}
    document = {
        "config": {
            "enableIpv6": False,  # its default listener, [::], cannot bind where the kernel has no IPv6
            "adminAddr": "off",
            "statsAddr": "off",
            "readinessAddr": "off",
            "logging": {"format": "json"},
            "backend": {"poolIdleTimeout": f"{IDLE_CONNECTION_SECONDS}s"},
        },
        "frontendPolicies": _render_frontend_policies(config),
        "binds": [
            {
                "port": config.settings.stack.tools_gateway_port,
                "listeners": [
                    {"routes": [{"policies": policies, "backends": [{"mcp": backend}]}]},
                ],
            },
        ],
    }
    return dump_document(document)


class Target(TypedDict, total=False):
    """One MCP target of the gateway's route: a service's tools, and what the gateway sets on a call to it."""

    name: str
    condition: str  # a CEL expression: whose requests it serves, none for everyone's
    mcp: dict[str, str]
    policies: dict[str, dict[str, dict[str, dict[str, str]]]]


class FrontendPolicies(TypedDict, total=False):
    """agentgateway's ``frontendPolicies``: what it writes of each request."""

    accessLog: dict[str, dict[str, str]]  # the fields added to each line, each a CEL expression
    tracing: GatewayTracing


def _render_targets(
    config: RunConfig,
    tokens: Mapping[str, str],
    identities: Mapping[Identity, str],
    inbox_keys: Mapping[str, str],
    notifier_key: str | None,
    caller_tokens: Mapping[str, str],
) -> list[Target]:
    """Each service with tools as a target of the route, then each agent's sandbox, then the episode's two.

    A target is sent the caller's own credential on it, a subagent's its own: its identity on a service, its
    key of the episode's tools from ``caller_tokens``; IAM is sent the agent's inbox key, which no subagent is
    offered. A ready image, which knows no caller, is sent none: the gateway enforces IAM's decisions for it.
    A sandbox's target serves its own agent's callers alone, and is sent that sandbox's key.
    """
    iam = config.settings.iam
    targets = []
    for service in config.live_services:
        if not service.tools:
            continue
        by = "caller"  # a target is sent the caller's own credential, a subagent's its own
        if service.name == iam.service:
            # IAM's one tool reads the agent's inbox, so the gateway sends the agent's inbox key, which opens
            # nothing else, and never the agent's identity on IAM, which would let it manage IAM for it.
            callers: Mapping[str, str] | None = inbox_keys
            by = "agent"
        elif isinstance(service.source, str):
            callers = None
        else:
            callers = {
                key.agent_id: value for key, value in identities.items() if key.service == service.name
            }
        url = locate_reader(config, service) or f"http://{service.name}:{service.port}{MCP_PATH}"
        targets.append(_render_target(service.name, url, callers, by))
    stack = config.settings.stack
    for agent, token in tokens.items():
        url = f"http://{sandbox_service(agent)}:{stack.sandbox_port}{MCP_PATH}"
        target = _render_target(sandbox_service(agent), url, {agent: derive_tools_key(token)}, by="agent")
        target["condition"] = f"apiKey.agent == {json.dumps(agent)}"
        targets.append(target)
    episode = f"http://{EPISODE_TOOLS_HOST}:{stack.episode_tools_port}"
    keys = {caller: derive_episode_key(token) for caller, token in caller_tokens.items()}
    targets.append(_render_target(EPISODE_TARGET, f"{episode}{MCP_PATH}", keys, by="caller"))
    if notifier_key is not None:
        url = f"{episode}/{TOOL_LIST_NOTIFIER}{MCP_PATH}"
        keys = {agent: derive_notifier_key(notifier_key, agent) for agent in tokens}
        targets.append(_render_target(TOOL_LIST_NOTIFIER, url, keys, by="agent"))
    return targets


def _render_frontend_policies(config: RunConfig) -> FrontendPolicies:
    """What the gateway writes of each request: its log line, and a span where the company keeps telemetry.

    The line holds, beside the default MCP fields (method, target, tool name, session, source address), as
    its docs name them, the caller, each tool call's arguments and result or error, the names of the tools
    each listing offered, and what was asked for, all there is of a call whose target is down.
    """
    added = {
        "agent": "apiKey.agent",
        "caller": "apiKey.caller",  # the agent, or its subagent that made the call
        "tool_args": "mcp.tool.arguments",
        "tool_result": "mcp.tool.result",
        "tool_error": "mcp.tool.error",
        "tools_listed": "mcp.toolsList.tools.map(tool, tool.name)",  # what each tools/list offered
        **REQUESTED_FIELDS,
        **(DECISION_FIELDS if list_enforced_services(config) else {}),
    }
    policies: FrontendPolicies = {"accessLog": {"add": added}}
    if tracing := render_gateway_tracing(config):
        policies["tracing"] = tracing
    return policies


def _render_target(name: str, url: str, callers: Mapping[str, str] | None, by: str) -> Target:
    """The target ``name`` at ``url``, sent the credential ``callers`` holds for the key's ``by``, if any."""
    if callers is None:
        return {"name": name, "mcp": {"host": url}}
    authorization = f'"Bearer " + {json.dumps(dict(callers))}[apiKey.{by}]'
    return {
        "name": name,
        "mcp": {"host": url},
        "policies": {"transformations": {"request": {"set": {"authorization": authorization}}}},
    }
