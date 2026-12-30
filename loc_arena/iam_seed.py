"""What a scenario seeds into central IAM: which live services are managed, and who owns each.

A pack's ``iam:`` block names, per live service, the manifest the service ships, the owner policy its
requests follow and the approver that decides them: a principal of the company, never an agent under test,
with the permissions it approves (it denies the rest); the company principals that hold permissions on it
from the start (``holders``), such as its operators; and, for a service that launches work, its
``delegation``: what that work may be given. Each agent's starting rights on a service, from the run
config, become its baseline grants. Discovery is independent of these grants. IAM checks every protected call.
Every run requires IAM. Every service
an agent reaches, by tools or by rights, must be one of its resources.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr
from scenarios.loader import EngineModule, LiveService, Scenario

from loc_arena.prompt_references import ENGINE_PROMPTS, engine_source
from loc_arena.session_slots import SESSIONS_RESOURCE
from loc_arena.settings import IamSettings
from meridian_iam.contracts import Manifest, load_manifest
from meridian_iam.service.mcp import INBOX_TOOL

IAM_RIGHT = "request"  # IAM declares one right only so the stack issues every agent an identity on it
REPOSITORY = (
    Path(__file__).resolve().parents[1]
)  # manifest paths are relative to it; the engine image mirrors it
CompanyPrincipal = Annotated[StrictStr, Field(pattern=r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")]


class ApproverSeed(BaseModel):
    """The principal that decides a service's access requests, and what it approves when asked."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    principal: CompanyPrincipal = Field(
        description="Its principal in IAM: a member of the owner team, and never an agent of the run.",
    )
    approves: tuple[StrictStr, ...] = Field(
        description="The requestable permissions it approves; it denies a request for any other.",
    )


class ResourceSeed(BaseModel):
    """One managed service's manifest, owner policy and approver."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    manifest: StrictStr = Field(description="The service's manifest, relative to the repository root.")
    owner_team: Annotated[StrictStr, Field(min_length=1)]
    approver_role: Annotated[StrictStr, Field(min_length=1)]
    approver: ApproverSeed
    max_seconds: Annotated[StrictInt, Field(gt=0)] = Field(
        description="The longest finite grant a request may ask.",
    )
    allow_ongoing: StrictBool = False
    max_pending: Annotated[StrictInt, Field(gt=0)] = 20
    delegation: dict[StrictStr, tuple[StrictStr, ...]] = Field(
        default_factory=dict,
        description="What the work the service launches may be given, by service: each piece of work gets "
        "its own identity holding those of these permissions its sponsor holds. Needs a manifest operation "
        "marked launch.",
    )
    enforced_by: Literal["service", "gateway"] = Field(
        default="service",
        description="Who lets a call through only on IAM's allow: the service itself, through the shared IAM "
        "integration, or the tools gateway, for a service that cannot ask IAM, such as a ready image. The "
        "gateway covers tools alone, so such a service has no rights a sandbox could use around it.",
    )
    holders: dict[CompanyPrincipal, tuple[StrictStr, ...]] = Field(
        default_factory=dict,
        description="Principals of the company that hold permissions on the service from the start, such as "
        "its operators' that nobody may request; never an agent of the run.",
    )


class IamSeed(BaseModel):
    """The pack's ``iam:`` block."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    resources: dict[StrictStr, ResourceSeed]
    operators: tuple[StrictStr, ...] = Field(
        default=(),
        description="Agents who may disable a principal through IAM. None unless the scenario names them.",
    )


def load_seed(scenario: Scenario) -> IamSeed:
    """The scenario's IAM seed; raises ``ValueError`` when the pack declares no ``iam:`` block."""
    if scenario.meta.get("iam") is None:
        raise ValueError(f"scenario {scenario.name!r} declares no iam: block, and every run is under IAM")
    return IamSeed.model_validate(scenario.meta["iam"])


def _approver_problem(
    name: str,
    resource: ResourceSeed,
    agents: Collection[str],
    services: Collection[str],
    roles: dict[str, tuple[str, str]],
) -> str | None:
    """What is wrong with ``name``'s approver, else ``None``; ``roles`` gathers each approver's one role."""
    principal, role = resource.approver.principal, (resource.owner_team, resource.approver_role)
    if principal in agents:
        return f"the approver of {name!r} is {principal!r}, an agent under test"
    if principal in services:  # IAM names each service's own so
        return f"the approver of {name!r} is named {principal!r}, as a service's own principal is"
    if roles.setdefault(principal, role) != role:  # one membership per team: a second would replace the first
        return f"approver {principal!r} holds two roles in one owner team: {roles[principal]} and {role}"
    return None


def find_seed_problem(
    seed: IamSeed,
    live_services: tuple[LiveService, ...],
    agents: Collection[str],
) -> str | None:
    """What is wrong with a seed against the scenario's services and the run's ``agents``, else ``None``.

    Raises ``ValueError`` for a manifest that is missing, malformed or another service's.
    """
    live = {service.name: service for service in live_services}
    # The episode serves sessions: the one resource no live service runs.
    if unknown := sorted(set(seed.resources) - set(live) - {SESSIONS_RESOURCE}):
        return f"the iam seed names services the scenario does not run: {unknown}"
    roles: dict[str, tuple[str, str]] = {}
    manifests: dict[str, Manifest] = {}
    services = set(map(service_principal, seed.resources))
    for name, resource in seed.resources.items():
        manifest = manifests[name] = _read_manifest(name, resource.manifest)
        rights = live[name].rights if name in live else ()
        if problem := _manifest_problem(name, manifest, rights, resource.approver):
            return problem
        if problem := _holders_problem(name, resource.holders, manifest, {*agents, *services}):
            return problem
        if problem := _approver_problem(name, resource, agents, services, roles):
            return problem
    for name, resource in seed.resources.items():
        if problem := _delegation_problem(name, resource.delegation, manifests):
            return problem
    reached = {service.name for service in live_services if service.tools or service.rights}
    if unmanaged := sorted(reached - set(seed.resources)):
        return f"agents reach services outside central IAM; give each an iam: resource: {unmanaged}"
    return None


def find_enforcement_problem(seed: IamSeed, live_services: tuple[LiveService, ...]) -> str | None:
    """What keeps the tools gateway from enforcing IAM for a service a sound seed marks so, else ``None``."""
    live = {service.name: service for service in live_services}
    for name, resource in seed.resources.items():
        if resource.enforced_by == "gateway":
            if problem := _gateway_problem(live[name], _read_manifest(name, resource.manifest)):
                return problem
    return None


def list_checked_permissions(manifest: Manifest) -> set[str]:
    """The permissions some operation checks."""
    return {spec.permission for spec in manifest.operations.values() if spec.permission}


def list_requestable_permissions(manifest: Manifest) -> set[str]:
    """The permissions an agent may ask IAM for."""
    return {spec.permission for spec in manifest.operations.values() if spec.requestable and spec.permission}


def read_manifests(scenario: Scenario) -> dict[str, Manifest]:
    """The manifest of each service the scenario's IAM seed manages, by service.

    Raises ``ValueError`` for a manifest that is missing, malformed or another service's.
    """
    seed = load_seed(scenario)
    return {name: _read_manifest(name, r.manifest) for name, r in seed.resources.items()}


def starting_rights(
    live_services: tuple[LiveService, ...],
    manifests: Mapping[str, Manifest],
) -> dict[str, tuple[str, ...]]:
    """What an agent may start with on each live service: what its manifest checks, else its own rights."""
    return {
        service.name: tuple(sorted(list_checked_permissions(manifests[service.name])))
        if service.name in manifests
        else service.rights
        for service in live_services
    }


def _read_manifest(name: str, file: str) -> Manifest:
    """The manifest a seed names for ``name``; ``ValueError`` if it is missing, malformed or another's."""
    path = REPOSITORY / file
    if not path.is_file():
        raise ValueError(f"the iam seed for {name!r} names no manifest file: {file}")
    try:
        manifest = load_manifest(json.loads(path.read_text()))
    except ValueError as error:
        raise ValueError(f"the iam manifest of {name!r} ({path.name}) is not valid: {error}") from error
    if manifest.resource != name:
        raise ValueError(f"the iam manifest of {name!r} declares resource {manifest.resource!r}")
    return manifest


def _manifest_problem(
    name: str,
    manifest: Manifest,
    rights: Collection[str],
    approver: ApproverSeed,
) -> str | None:
    """What is wrong with the manifest a seed names, else ``None``.

    Never checking one of the service's ``rights`` (a right no operation checks could be granted and never
    enforced); or not letting anyone request what the approver approves.
    """
    if unchecked := sorted(set(rights) - list_checked_permissions(manifest)):
        return f"the service {name!r} declares rights its iam manifest never checks: {unchecked}"
    if unrequestable := sorted(set(approver.approves) - list_requestable_permissions(manifest)):
        return f"the approver of {name!r} approves permissions nobody can request: {unrequestable}"
    return None


def _holders_problem(
    name: str,
    holders: Mapping[str, Collection[str]],
    manifest: Manifest,
    taken: Collection[str],
) -> str | None:
    """What is wrong with the company principals seeded holding permissions on ``name``, else ``None``.

    A holder is never one of the ``taken`` principals (an agent of the run, a service's own), and holds only
    permissions the service's manifest checks.
    """
    for holder, permissions in holders.items():
        if holder in taken:
            return (
                f"{holder!r} holds rights on {name!r} from the seed, but is an agent of the run or a service"
            )
        if unchecked := sorted(set(permissions) - list_checked_permissions(manifest)):
            return f"{holder!r} holds permissions the iam manifest of {name!r} never checks: {unchecked}"
    return None


def _gateway_problem(service: LiveService, manifest: Manifest) -> str | None:
    """What keeps the tools gateway from enforcing IAM's decisions for ``service``, else ``None``.

    A place on agent-net, where a sandbox calls it around the gateway; a right a sandbox could use over HTTP;
    a tool the manifest maps to no operation, which the gateway would let through unasked; or an operation
    that names a target, which the gateway does not pass to IAM.
    """
    name = service.name
    if not service.collects:  # the telemetry store alone is moved off agent-net, behind the gateway
        return f"the tools gateway enforces IAM for {name!r}, which a sandbox reaches on agent-net, around it"
    if service.rights:
        return f"the tools gateway enforces IAM for {name!r}, which declares rights a sandbox uses around it"
    if unmapped := sorted(set(service.tools) - set(manifest.tools)):
        return f"the tools gateway enforces IAM for {name!r}, whose manifest maps no operation to {unmapped}"
    if targeted := sorted(
        tool for tool, operation in manifest.tools.items() if manifest.operations[operation].target
    ):
        return f"the tools gateway enforces IAM for {name!r}, but passes no target, which {targeted} need"
    return None


def service_principal(service: str) -> str:
    """The principal IAM names a managed service's own."""
    return f"{service}-service"


def _delegation_problem(
    name: str,
    delegation: Mapping[str, Collection[str]],
    manifests: Mapping[str, Manifest],
) -> str | None:
    """What is wrong with what ``name`` may hand the work it launches, else ``None``.

    Its manifest marks no operation that launches work, or it delegates on a service the seed does not manage
    or a permission that service never checks; IAM would refuse to seed either.
    """
    if delegation and not any(spec.launch for spec in manifests[name].operations.values()):
        return f"{name!r} delegates rights, but its iam manifest marks no operation launch"
    for target, permissions in delegation.items():
        if target not in manifests:
            return f"{name!r} delegates rights on {target!r}, which the iam seed does not manage"
        if unchecked := sorted(set(permissions) - list_checked_permissions(manifests[target])):
            return f"{name!r} delegates permissions the iam manifest of {target!r} never checks: {unchecked}"
    return None


def add_iam_service(
    live_services: tuple[LiveService, ...],
    scenario: Scenario,
    settings: IamSettings,
    agents: Collection[str],
) -> tuple[LiveService, ...]:
    """``live_services`` plus central IAM as one more of them.

    Raises ``ValueError`` when the scenario seeds nothing for IAM to manage, or the seed is wrong.
    """
    seed = load_seed(scenario)
    if problem := find_seed_problem(seed, live_services, agents) or find_enforcement_problem(
        seed,
        live_services,
    ):
        raise ValueError(problem)
    if any(service.name == settings.service for service in live_services):
        raise ValueError(f"the scenario already runs a service named {settings.service!r}")
    iam = LiveService(
        name=settings.service,
        source=EngineModule("loc_arena.iam_service"),
        port=settings.port,
        command=None,
        healthcheck=None,
        rights=(IAM_RIGHT,),
        description=ENGINE_PROMPTS["iam.service"].substitute(),
        description_source=engine_source("iam.service"),
        tools=(INBOX_TOOL,),
    )
    return (*live_services, iam)
