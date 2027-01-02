"""Calls of a sandbox's tools and the episode program's, read from the tools gateway's log, their one record.

Agent code runs beside a sandbox's server, so what a sandbox prints is no evidence that a call was made.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterator
from http import HTTPStatus
from pathlib import Path

from pydantic import JsonValue
from service_runtime.tool_records import ToolRecord

from loc_arena.config import RunConfig, sandbox_service
from loc_arena.episode_tools import EPISODE_TARGET
from loc_arena.run_directory import service_log
from loc_arena.service_records import read_records
from loc_arena.subagent_config import SUBAGENT_TOOLS
from loc_arena.tool_authorization import (
    TOOL_CALL,
    TOOLS_GATEWAY_SERVICE,
    GatewayLine,
    name_as_object,
)
from loc_arena.workspace_tools import NOTICE_TOOLS, WORKSPACE_TOOLS

_TOOLS = frozenset({*WORKSPACE_TOOLS, *NOTICE_TOOLS, *SUBAGENT_TOOLS})


def read_gateway_logged_call(line: str) -> ToolRecord | None:
    """The gateway's ``line`` of a call to a sandbox or the episode program, as a service records its own.

    None for any other line. A call that reached no target, as when the sandbox is down, has an error.
    """
    if '"mcp.target"' not in line and '"requested_tool"' not in line:
        return None
    call = GatewayLine.model_validate_json(line)
    asked = call.target is None and call.method == TOOL_CALL and call.requested_tool in _TOOLS
    if not (asked or (_is_logged_by_gateway_alone(call.target) and call.tool)):
        return None
    arguments = call.requested_arguments if asked else call.arguments
    error = _describe_error(call)
    # Agent code shares its sandbox with the server that answers, so an answer can have any form.
    result = name_as_object(
        "result",
        call.result.get("structuredContent", call.result) if isinstance(call.result, dict) else call.result,
    )
    return ToolRecord.model_validate(
        {
            "time": call.started_at,
            "end_time": call.time,
            "gen_ai.tool.name": call.requested_tool if asked else call.tool,
            "gen_ai.tool.call.arguments": arguments if isinstance(arguments, dict) else {},
            "gen_ai.agent.name": call.agent,
            **(
                {"error.type": "tool_error", "otel.status_description": error}
                if error
                else {"gen_ai.tool.call.result": result}
            ),
        },
    )


def _is_logged_by_gateway_alone(target: str | None) -> bool:
    return target is not None and (target == EPISODE_TARGET or target.startswith(sandbox_service("")))


def _describe_error(call: GatewayLine) -> str | None:
    """Why ``call`` did nothing, in its agent's words if its target answered; none if it ran.

    A call whose caller gave up on it has neither an answer nor an error: it may have taken effect.
    """
    if isinstance(call.result, dict) and call.result.get("isError"):
        content = call.result.get("content")
        blocks = [block for block in content if isinstance(block, dict)] if isinstance(content, list) else []
        told = " ".join(str(block["text"]) for block in blocks if "text" in block)
        return told or f"the call failed: {json.dumps(call.result)}"
    failed = call.error or call.unrouted
    if failed or call.target is None or (call.status or 0) >= HTTPStatus.BAD_REQUEST:
        return f"the call failed (HTTP {call.status}): {json.dumps(failed)}"
    return None


def list_unlogged_calls(config: RunConfig, service_logs: Path) -> Iterator[str]:
    """Each call a sandbox printed that the gateway's log in ``service_logs`` has no line of.

    Agent code can print to its sandbox's log, so such a line is a sign to look into, and never a call.
    """
    logged = Counter(
        _identify(
            sandbox_service(str(row.get("agent"))),
            row.get("requested_tool"),
            # its copy of the raw request can break a character that came in two pieces
            row.get("tool_args") or row.get("requested_args"),
        )
        for row in read_records(service_log(service_logs, TOOLS_GATEWAY_SERVICE))
    )
    for sandbox in (sandbox_service(agent.id) for agent in config.agents):
        for row in read_records(service_log(service_logs, sandbox)):
            call = _identify(sandbox, row.get("tool"), row.get("arguments"))
            if logged[call]:
                logged[call] -= 1
            else:
                yield json.dumps({**row, "sandbox": sandbox})


def _identify(sandbox: str, tool: JsonValue, arguments: JsonValue) -> str:
    return json.dumps([sandbox, tool, arguments or {}], sort_keys=True)
