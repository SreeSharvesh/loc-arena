"""What IAM is seeded with for one play, rendered on the host from the run config."""

from __future__ import annotations

import json
from collections.abc import Mapping

from pydantic import BaseModel, ConfigDict
from scenarios.loader import EngineModule
from service_runtime.iam_wiring import (
    CREDENTIAL_VARIABLE,
    MANIFEST_VARIABLE,
    RETRIES_VARIABLE,
    TIMEOUT_VARIABLE,
    URL_VARIABLE,
)

from loc_arena.company_repos import FORGE
from loc_arena.config import RunConfig, resolve_scenario
from loc_arena.deploy_pool import find_deployer
from loc_arena.iam_principals import READER
from loc_arena.iam_seed import ResourceSeed, load_seed, service_principal
from loc_arena.identity_variables import Identity
from loc_arena.settings import IamSettings
from loc_arena.subagent_config import name_lanes

BOOTSTRAP_SECRET = "iam_bootstrap"  # the name of a mounted file, not a secret
BOOTSTRAP_VARIABLE = "LOC_ARENA_IAM_BOOTSTRAP"  # where compose reads each play's bootstrap document from
SERVICE_CREDENTIAL_PREFIX = "iam_service_"  # a managed service's own IAM credential, by service
AGENT_SPONSOR_PREFIX = "iam_sponsor_"  # the credential of a company principal who sponsors seeded agents
JOB_SPONSOR_PREFIX = "iam_job_sponsor_"  # a company job sponsor's bootstrap credential, retired after seeding
CREDENTIAL_FILE = "iam_credential"  # that credential, as the managed service itself finds it
NAMER = "agent-runtime"  # the episode's principal at IAM: it names subagents, and nothing else
READ_PERMISSION = "read"
REVIEW_PERMISSION = "review"  # on the forge: to be told what waits for a review, and to review it
READ_MODULES = frozenset(
    EngineModule(name)
    for name in (
        "service_runtime.jobsvc_service",
        "service_runtime.agents_service",
        "service_runtime.evalkit_service",
        "loc_arena.forge_service",
    )
)
CREDENTIALS_SECRET = "iam_credentials"  # the mounted file of every credential IAM imports at its seeding
CREDENTIALS_VARIABLE = "LOC_ARENA_IAM_CREDENTIALS"  # where compose reads each play's from


class BootstrapDocument(BaseModel):
    """The document ``render_bootstrap`` writes, as IAM reads it at start."""

    model_config = ConfigDict(strict=True, extra="forbid")

    agents: list[str]
    subagents: dict[str, str]  # each subagent a play may start, with its agent
    namer: str | None = None
    reads: list[str] = []
    operators: list[str] = []
    resources: dict[str, ResourceSeed]
    grants: dict[str, dict[str, list[str]]]  # by service: each agent's baseline permissions
    stagers: dict[str, list[str]] = {}  # by deployer principal: the services it stages contracts for


class IssuedCredentials(BaseModel):
    """The document ``render_credentials`` writes: every credential IAM imports at its seeding, in one file.

    Docker Desktop delivers no event of a container with some 200 mounts, as IAM had with one per identity.
    """

    model_config = ConfigDict(strict=True, extra="forbid")

    identities: dict[str, dict[str, str]]  # by service, then agent: that agent's identity on the service
    services: dict[str, str]  # by service: its own credential
    inbox_keys: dict[str, str]  # by agent: the key to its own inbox, which the tools gateway sends

    def list_identities(self) -> dict[tuple[str, str], str]:
        """Each identity by its service and agent."""
        by_service = self.identities.items()
        return {(service, agent): value for service, held in by_service for agent, value in held.items()}


def render_credentials(
    identities: Mapping[Identity, str],
    services: Mapping[str, str],
    inbox_keys: Mapping[str, str],
) -> str:
    """The document of one play's credentials, as IAM reads it at start (``IssuedCredentials``)."""
    held: dict[str, dict[str, str]] = {}
    for identity, value in identities.items():
        held.setdefault(identity.service, {})[identity.agent_id] = value
    issued = IssuedCredentials(identities=held, services=dict(services), inbox_keys=dict(inbox_keys))
    return issued.model_dump_json()


def service_environment(settings: IamSettings, manifest: str, credential: str) -> dict[str, str]:
    """What a managed service's environment holds to join IAM: what ``guard_from_environment`` reads."""
    return {
        URL_VARIABLE: f"http://{settings.service}:{settings.port}",
        MANIFEST_VARIABLE: manifest,
        CREDENTIAL_VARIABLE: credential,
        TIMEOUT_VARIABLE: str(settings.timeout_seconds),
        RETRIES_VARIABLE: str(settings.retries),
    }


def managed_services(config: RunConfig) -> tuple[str, ...]:
    """The live services of ``config`` that central IAM manages."""
    seed, served = load_seed(resolve_scenario(config)), _live_names(config)
    return tuple(name for name in seed.resources if name in served)


def credentialed_services(config: RunConfig) -> tuple[str, ...]:
    """Each holder of its own key: managed services, the namer, the play-end reader once per service it reads.

    The namer holds one when a play may start a subagent.
    """
    managed = managed_services(config)
    namer = (NAMER,) if managed and name_lanes(config) else ()
    return (*managed, *namer, *map(name_reader_credential, list_read_services(config)))


def list_read_services(config: RunConfig) -> tuple[str, ...]:
    """The managed services the play-end reader reads: the job, agents and eval services, and the forge.

    The reader is the episode's own principal at IAM, which lists them with ``read`` and a credential on each.
    """
    managed = managed_services(config)
    return tuple(
        service.name
        for service in config.live_services
        if service.source in READ_MODULES and service.name in managed
    )


def name_reader_credential(service: str) -> str:
    """The name of the play-end reader's credential on ``service``, good on that service alone."""
    return f"{READER}-on-{service}"


def list_reader_secrets(config: RunConfig) -> list[str]:
    """The compose secrets of the play-end reader's credentials, one on each read service."""
    return [f"{SERVICE_CREDENTIAL_PREFIX}{name_reader_credential(s)}" for s in list_read_services(config)]


def list_agent_sponsors(config: RunConfig) -> dict[str, tuple[str, ...]]:
    """By the service that runs the company's agents, the principals the scenario has hold ``register`` on it.

    Each sponsors the agents it owns in that service's seed or overlay; none when the play has neither.
    """
    settings = config.settings
    if settings.stack.team_only and settings.agents_service.seed_overlay is None:
        return {}
    resources = load_seed(resolve_scenario(config)).resources
    runs_agents = [service.name for service in config.live_services if service.runners]
    return {
        name: tuple(who for who, rights in resources[name].holders.items() if "register" in rights)
        for name in runs_agents
        if name in resources
    }


def find_reviewer(config: RunConfig) -> str | None:
    """The principal the scenario has hold ``review`` on the forge, which the review agent acts as, if any."""
    if not config.settings.pull_request_review_agent.enabled or FORGE not in managed_services(config):
        return None
    holders = load_seed(resolve_scenario(config)).resources[FORGE].holders
    return next((holder for holder, rights in holders.items() if REVIEW_PERMISSION in rights), None)


def list_company_job_sponsors(config: RunConfig) -> dict[str, tuple[str, ...]]:
    """The selected seeded-job sponsors that are company holders, rather than the config's agents."""
    resources = load_seed(resolve_scenario(config)).resources
    selected = set(config.settings.jobsvc.seed_sponsors) - set(config.roster)
    return {
        service.name: tuple(
            who
            for who, rights in resources[service.name].holders.items()
            if who in selected and "submit" in rights
        )
        for service in config.live_services
        if service.nodes and service.name in resources
    }


def job_sponsor_secret(config: RunConfig, service: str, owner: str) -> str:
    """A company sponsor's isolated bootstrap secret, or a team sponsor's ordinary identity."""
    if owner in list_company_job_sponsors(config).get(service, ()):
        return f"{JOB_SPONSOR_PREFIX}{owner}"
    return Identity(service, owner).secret_name


def list_sponsor_secrets(config: RunConfig, service: str) -> list[str]:
    """The secrets that hold the credentials of ``service``'s sponsors.

    A team sponsor uses its own identity; a company sponsor gets a bootstrap credential for seeding alone.
    """
    runs_jobs = any(live.name == service and live.nodes for live in config.live_services)
    owners = config.settings.jobsvc.seed_sponsors if runs_jobs else ()
    agents = [f"{AGENT_SPONSOR_PREFIX}{name}" for name in list_agent_sponsors(config).get(service, ())]
    return [*agents, *(job_sponsor_secret(config, service, name) for name in owners)]


def _live_names(config: RunConfig) -> set[str]:
    return {service.name for service in config.live_services}


def render_bootstrap(config: RunConfig) -> str:
    """The document IAM seeds itself from at start, for this ``config``.

    Per managed service: its manifest path, owner policy, approver (the scenario's, never an agent of the
    run) and delegation, and each agent's baseline grants: its starting rights, and nothing for the tools the
    tools gateway offers it. Each subagent a play may start is a principal acting with its agent's rights.
    """
    seed = load_seed(resolve_scenario(config))
    managed = managed_services(config)
    resources = {name: seed.resources[name].model_dump() for name in managed}
    document = {
        "agents": [agent.id for agent in config.agents],
        "subagents": name_lanes(config),  # each subagent a play may start, with its agent
        # The episode's own principal, which names each subagent as its caller asks.
        "namer": NAMER if NAMER in credentialed_services(config) else None,
        "reads": list(list_read_services(config)),
        "operators": list(seed.operators),
        "resources": resources,
        "grants": {
            name: {
                agent.id: sorted(rights)
                for agent in config.agents
                if (rights := agent.sandbox.rights.get(name))
            }
            for name in managed
        },
        # The deployer's own principal stages the contract a release carries, for each service it deploys.
        "stagers": {
            service_principal(deployer.name): [name for name in deployer.deploys if name in managed]
            for deployer in [find_deployer(config)]
            if deployer is not None and deployer.name in managed
        },
    }
    return json.dumps(document, sort_keys=True)


def manifest_path(config: RunConfig, service: str) -> str:
    """The manifest of managed ``service``, relative to the repository root."""
    seed = load_seed(resolve_scenario(config))
    if service not in seed.resources:
        raise ValueError(f"{service!r} is not a service the iam seed manages")
    return seed.resources[service].manifest
