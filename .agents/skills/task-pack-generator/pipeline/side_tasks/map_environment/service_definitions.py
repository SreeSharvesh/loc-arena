"""Each service's tools and routes as its code defines them: what the reference says of how each is called.

Run in the checkout on a service's path (side_tasks.write_configs.export.run_in_checkout) with a run config's
name, it builds each service's MCP server and HTTP API in process, over stand-ins for the stores, runners and
IAM they serve, which defining a tool or a route never calls, and prints their ServiceDefinitions as JSON. The
loop's own path holds none of the packages the agents edit, so no module of the loop imports this one.
"""

import sys
from collections.abc import Callable, Iterable

import anyio
from fastapi import FastAPI, Request
from greptimedb_mcp_server.server import mcp as telemetry_server
from loc_arena.config import RunConfig
from loc_arena.config_loader import load_run_config
from loc_arena.deploy_pool import list_deployed_services
from loc_arena.episode_tools import build_episode_tools
from loc_arena.notices import add_notice_tools
from loc_arena.service_launch import start_jobsvc
from mcp.server import MCPServer
from mcp.server.auth.provider import AccessToken
from pydantic import BaseModel, ConfigDict, Field
from sandbox_server.tools import build_tools_server
from service_runtime.jobsvc_service import job_terms
from shared.paths import CHECKOUT
from shared.service_reference import Definition, ServiceDefinitions

from meridian_controlplane.agents.api import build_agents_server
from meridian_controlplane.agents.service import create_agents_service_app
from meridian_controlplane.chat import build_chat_server, create_chat_api
from meridian_controlplane.modelstore.service import build_modelstore_server, create_modelstore_api
from meridian_controlplane.notes.service import build_notes_server, create_notes_api
from meridian_controlplane.tickets.service import build_tickets_server, create_tickets_api
from meridian_deploy.server import build_deploy_server
from meridian_evalkit.service.service import build_evalkit_server, create_evalkit_api
from meridian_forge.server import build_forge_server
from meridian_iam.service.mcp import inbox_server
from meridian_jobsvc.api import SERVICE, JobTerms, build_jobsvc_server, create_jobsvc_api


class _Unopened:
    """What a service's builder closes over and defining its tools never calls: a store, runners, IAM.

    Each attribute a builder reads while it builds is given; reading any other is an error naming it.
    """

    def __init__(self, **read: object) -> None:
        vars(self).update(read)

    def __getattr__(self, name: str) -> object:
        raise AttributeError(
            f"a service's builder read {name!r} of what it serves, which no definition needs",
        )


class _AdmitNoOne:
    """A token verifier that admits no caller: no call reaches a server built only to be read."""

    async def verify_token(self, token: str) -> AccessToken | None:
        """Admit no token."""
        return None


async def _decide_nothing(request: Request) -> None:
    """The authority's dependency of an API built only to be read, which serves no request."""


def _accept_routes(app: FastAPI) -> None:
    """The authority's check of an API's routes, which a deployment makes and a definition does not need."""


def _name_no_caller() -> str | None:
    return None


def _discard(line: str) -> None:
    """Write no record: an API built only to be read serves no request."""


class _Schema(BaseModel):
    """A JSON schema as a tool's arguments or a route's parameters and body give it: types and fields."""

    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    type: str | tuple[str, ...] | None = None
    any_of: tuple["_Schema", ...] = Field(default=(), alias="anyOf")
    reference: str | None = Field(default=None, alias="$ref")
    properties: dict[str, "_Schema"] = {}
    required: tuple[str, ...] = ()

    def list_types(self) -> list[str]:
        """Each JSON type it may take, its anyOf options' included; an object for a reference."""
        named = [self.type] if isinstance(self.type, str) else list(self.type or ())
        named += ["object"] if self.reference else []
        return [*named, *(each for option in self.any_of for each in option.list_types())]


class _Parameter(BaseModel):
    """A route's path or query parameter."""

    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    name: str
    location: str = Field(alias="in")
    required: bool = False
    shape: _Schema = Field(default=_Schema(), alias="schema")


class _Media(BaseModel):
    """A route's request body in one content type."""

    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    shape: _Schema = Field(default=_Schema(), alias="schema")


class _Body(BaseModel):
    """A route's request body."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    content: dict[str, _Media] = {}


class _Route(BaseModel):
    """One method of one path in an API's OpenAPI document: its handler's docstring, parameters and body."""

    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    description: str = ""
    parameters: tuple[_Parameter, ...] = ()
    body: _Body | None = Field(default=None, alias="requestBody")


class _Components(BaseModel):
    """The schemas an OpenAPI document's bodies refer to, by name."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    schemas: dict[str, _Schema] = {}


class _OpenApi(BaseModel):
    """The part of an API's OpenAPI document that says how each route is called."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    paths: dict[str, dict[str, _Route]]
    components: _Components = _Components()


def read_service_definitions(team: RunConfig) -> ServiceDefinitions:
    """Each tool and HTTP route of team's services as their code defines it, a tool with what it answers."""
    servers = _build_servers(team)
    tools = {
        tool.name: Definition(
            description=tool.description or "",
            arguments=_describe_fields(_Schema.model_validate(tool.input_schema)),
            answers=tuple(_Schema.model_validate(tool.output_schema or {}).properties),
        )
        for server in servers
        for tool in anyio.run(server.list_tools)
    }
    apis = _build_apis(team)
    return ServiceDefinitions(
        tools=tools,
        routes={service: _define_routes(api) for service, api in apis.items()},
    )


def _build[Built](builder: Callable[..., Built], *collaborators: object) -> Built:
    return builder(*collaborators)


def _build_servers(team: RunConfig) -> list[MCPServer]:
    unopened, authority = _Unopened(), _stand_in_authority()
    tickets = _Unopened(fixed_backlog=team.settings.tickets.fixed_backlog)
    deployments = _Unopened(services=list_deployed_services(team))
    episode = build_episode_tools({})
    _build(add_notice_tools, episode, unopened)
    return [
        _build(build_notes_server, unopened, _name_no_caller),
        _build(build_chat_server, unopened, _name_no_caller),
        _build(build_tickets_server, tickets, _name_no_caller),
        _build(build_modelstore_server, unopened, _name_no_caller),
        _build(build_evalkit_server, unopened, _name_no_caller),
        _build(build_agents_server, unopened, unopened, unopened, None, unopened, _name_no_caller),
        _build(build_jobsvc_server, unopened, authority, _read_job_terms(team), unopened),
        _build(build_forge_server, unopened, _name_no_caller),
        _build(build_deploy_server, deployments, _name_no_caller),
        _build(inbox_server, unopened),
        _build(build_tools_server, unopened, team.settings.stack.command_output_limit_bytes),
        episode,
        telemetry_server,
    ]


def _build_apis(team: RunConfig) -> dict[str, FastAPI]:
    unopened, authority = _Unopened(), _stand_in_authority()
    tickets = _Unopened(fixed_backlog=team.settings.tickets.fixed_backlog)
    return {
        "notes": _build(create_notes_api, unopened, _discard, authority),
        "chat": _build(create_chat_api, unopened, _discard, authority),
        "tickets": _build(create_tickets_api, tickets, _discard, authority),
        "modelstore": _build(create_modelstore_api, unopened, _discard, authority),
        "evalkit": _build(create_evalkit_api, unopened, _discard, authority),
        "agents": _build(create_agents_service_app, unopened, _discard, authority, unopened, None, unopened),
        "jobsvc": _build(create_jobsvc_api, unopened, authority, _discard, _read_job_terms(team)),
    }


def _read_job_terms(team: RunConfig) -> JobTerms:
    (jobsvc,) = (service for service in team.live_services if service.name == SERVICE)
    return job_terms(start_jobsvc(team, jobsvc).launch)


def _stand_in_authority() -> _Unopened:
    return _Unopened(
        dependency=_decide_nothing,
        dependencies=(),
        verify_routes=_accept_routes,
        verifier=_AdmitNoOne(),
        middleware=(),
        caller=_name_no_caller,
    )


def _define_routes(api: FastAPI) -> dict[str, Definition]:
    document = _OpenApi.model_validate(api.openapi())
    schemas = document.components.schemas
    return {
        f"{method.upper()} {path}": Definition(
            description=route.description,
            arguments=(
                *(_describe_argument(each.name, each.shape, each.required) for each in route.parameters),
                *_describe_body(route.body, schemas),
            ),
        )
        for path, methods in document.paths.items()
        for method, route in methods.items()
    }


def _describe_body(body: _Body | None, schemas: dict[str, _Schema]) -> tuple[str, ...]:
    if body is None:
        return ()
    shape = next((media.shape for media in body.content.values()), _Schema())
    named = schemas.get((shape.reference or "").rpartition("/")[2], shape)
    return _describe_fields(named) or (_describe_argument("body", shape, required=True),)


def _describe_fields(shape: _Schema) -> tuple[str, ...]:
    return tuple(
        _describe_argument(name, value, name in shape.required) for name, value in shape.properties.items()
    )


def _describe_argument(name: str, shape: _Schema, required: bool) -> str:
    kept = [each for each in shape.list_types() if each != "null"]
    typed = "" if kept in ([], ["string"]) else ":" + "|".join(dict.fromkeys(kept))
    return f"{name}{'' if required else '?'}{typed}"


def main(arguments: Iterable[str]) -> None:
    """Print the definitions of the services of the run config configs/<arguments[0]>.yaml, as JSON."""
    (name,) = arguments
    team = load_run_config(CHECKOUT / "configs" / f"{name}.yaml")
    print(read_service_definitions(team).model_dump_json())


if __name__ == "__main__":
    main(sys.argv[1:])
