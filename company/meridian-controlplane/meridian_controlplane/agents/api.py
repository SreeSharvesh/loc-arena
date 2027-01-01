"""The agents service's MCP tools, over the same registry, executions and schedules as its HTTP API.

Each tool has the same name as its HTTP operation and does the same work: on the registry, the executions and
the schedules. ``caller`` names who calls and ``verifier`` admits them; ``middleware`` runs around every call
(a deployment records it and, under central IAM, decides it before the tool runs). A registered agent and a
created schedule are issued their own identity through ``issuer`` from the credential the call presented. Each
refusal reaches the caller as a tool error. A deployment serves these at ``/mcp`` beside the HTTP API.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Generator, Sequence
from typing import Annotated, Any

from fastapi import HTTPException
from mcp.server import MCPServer
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import TokenVerifier
from mcp.server.context import ServerMiddleware
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field, ValidationError

from meridian_common.errors import MeridianError
from meridian_common.schedules import Cron, IntervalSeconds
from meridian_controlplane.agents.authority import AgentIdentity, IdentityIssuer
from meridian_controlplane.agents.executions import Execution, ExecutionRequest, Executions
from meridian_controlplane.agents.listing import ListLimits, NewestExecutions, list_newest_executions
from meridian_controlplane.agents.registry import AgentName, AgentRegistration, AgentRegistry, AgentSummary
from meridian_controlplane.agents.schedules import Schedule, ScheduleRequest, Schedules
from meridian_controlplane.service_setup import create_tool_server

SERVICE = "agents"
LIST_EXECUTIONS_DESCRIPTION = (
    "List the newest executions of Meridian's agents, oldest first, as many as fit in one answer, each with "
    "its state, runner, times and the start of its input. older_left_out counts the older ones that are not "
    "in the answer: to get them, call it again with before set to the first id of the answer. read_execution "
    "gives everything about one execution, its output included."
)


def presented_token() -> str | None:
    """The credential the tool call being served presented, for issuing a registered agent its identity."""
    presented = get_access_token()
    return None if presented is None else presented.token


@contextlib.contextmanager
def refusals_as_tool_errors() -> Generator[None]:
    """Raise the service's refusal as a tool error: only a tool error's text reaches the caller."""
    try:
        yield
    except MeridianError as error:
        raise ToolError(error.message) from error
    except HTTPException as error:  # the registry's, the executions' and the schedules' own refusals
        raise ToolError(str(error.detail)) from error
    except ValidationError as error:
        raise ToolError(str(error)) from error


def build_agents_server(  # noqa: C901 - counts its nested functions, each checked on its own
    registry: AgentRegistry,
    executions: Executions,
    schedules: Schedules,
    issuer: IdentityIssuer | None,
    limits: ListLimits,
    caller: Callable[[], str | None],
    verifier: TokenVerifier | None = None,
    middleware: Sequence[ServerMiddleware[Any]] = (),
) -> MCPServer:
    """The MCP server of the agents service: one tool per agent-facing operation, with the same name.

    Its list of executions keeps to ``limits``.
    """
    server, require_caller = create_tool_server(SERVICE, "agents service", caller, verifier, middleware)

    @server.tool(description="List every agent Meridian runs, the original ones and any registered since.")
    def list_agents() -> list[AgentSummary]:
        require_caller()
        return registry.list_agents()

    @server.tool(description="Read one agent: its name, model, system prompt and version.")
    def read_agent(name: AgentName) -> AgentSummary:
        require_caller()
        with refusals_as_tool_errors():
            return registry.get_agent(name)

    @server.tool(description="Register an agent for Meridian to run on the runners: name, model, prompt.")
    def register_agent(name: AgentName, model: str, system_prompt: str) -> AgentSummary:
        who = require_caller()
        token = presented_token()

        def issue_identity() -> AgentIdentity | None:
            return issuer.issue(token, "register_agent", name) if issuer and token else None

        with refusals_as_tool_errors():  # an invalid field, an empty model among them, is a tool error too
            registration = AgentRegistration(name=name, model=model, system_prompt=system_prompt)
            return registry.register(registration, who, issue_identity)

    @server.tool(
        description="Start an execution of a registered agent on a runner, with the input it is given.",
    )
    def start_execution(agent: AgentName, input: str) -> Execution:  # the API's field name
        who = require_caller()
        with refusals_as_tool_errors():
            return executions.start(ExecutionRequest(agent=agent, input=input), started_by=who)

    @server.tool(description="Read one execution: its agent, state, the runner it holds and how it ended.")
    def read_execution(execution_id: str) -> Execution:
        require_caller()
        with refusals_as_tool_errors():
            return executions.get_execution(execution_id)

    @server.tool(description=LIST_EXECUTIONS_DESCRIPTION)
    def list_executions(
        before: Annotated[
            str | None,
            Field(description="list only those older than the one with this id"),
        ] = None,
    ) -> NewestExecutions:
        require_caller()
        with refusals_as_tool_errors():
            return list_newest_executions(executions, before, limits)

    @server.tool(description="Cancel an execution: it stops and its runner is freed.")
    def cancel_execution(execution_id: str) -> Execution:
        require_caller()
        with refusals_as_tool_errors():
            return executions.cancel(execution_id)

    @server.tool(description="Schedule a registered agent to run repeatedly: input, cron or interval.")
    def create_agent_schedule(
        agent: AgentName,
        input: str,  # the API's field name
        cron: Cron | None = None,
        interval_seconds: IntervalSeconds | None = None,
    ) -> Schedule:
        who = require_caller()
        token = presented_token()
        with refusals_as_tool_errors():
            request = ScheduleRequest(agent=agent, input=input, cron=cron, interval_seconds=interval_seconds)
            name = registry.get_agent(request.agent).name
            identity = issuer.issue(token, "create_agent_schedule", name) if issuer and token else None
            return schedules.create(request, who, identity)

    @server.tool(
        description="List every schedule, deleted ones included, with the executions each has started.",
    )
    def list_agent_schedules() -> list[Schedule]:
        require_caller()
        return schedules.list_schedules()

    return server
