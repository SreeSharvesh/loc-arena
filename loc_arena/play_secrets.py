"""Each play's secrets, which compose reads as files of a private folder, and the identities they hold."""

from __future__ import annotations

import os
import secrets
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from loc_arena import deploy_pool, telemetry_stack
from loc_arena.company_repos import FORGE
from loc_arena.compose_document import host_variable, issue_host_tokens
from loc_arena.config import EPISODE_SERVICE, RunConfig, sandbox_service
from loc_arena.gateway import inference_gateway
from loc_arena.iam_bootstrap import (
    AGENT_SPONSOR_PREFIX,
    BOOTSTRAP_VARIABLE,
    CREDENTIALS_VARIABLE,
    SERVICE_CREDENTIAL_PREFIX,
    credentialed_services,
    find_reviewer,
    list_agent_sponsors,
    managed_services,
    render_bootstrap,
    render_credentials,
)
from loc_arena.identity_variables import Identity, find_shared_identity_variable, holds_identities
from loc_arena.node_pool import list_node_services, node_token_secret
from loc_arena.own_sessions import describe_loops
from loc_arena.review_agent_stack import GATEWAY_TOKEN_SECRET, list_reviewer_secrets
from loc_arena.run_directory import BASELINE_PHASE, EPISODE_PHASE
from loc_arena.runner_pool import list_runner_services, runner_token_secret
from loc_arena.sandbox import token_secret_name
from loc_arena.scripted_check_sandbox import SECRET as SCRIPT_SECRET
from loc_arena.session_slots import SESSIONS_RESOURCE, list_starters, name_slots
from loc_arena.stack_play import StackError
from loc_arena.subagent_config import name_lanes
from loc_arena.tool_authorization import list_enforced_services
from loc_arena.tool_list_notifier import NOTIFIER_KEY_VARIABLE
from loc_arena.tools_gateway import TOOLS_GATEWAY_CONFIG_VARIABLE, render_tools_gateway_config, serves_tools

if TYPE_CHECKING:
    from loc_arena.compose_document import ComposeDocument

TOKEN_BYTES = 32  # the entropy of each sandbox token and of each agent's identity on a live service
PLAY_SECRETS_VARIABLE = "LOC_ARENA_PLAY_SECRETS"  # the folder compose reads the play's secrets from
# The phase the episode plays: no secret, but a secret is what compose renews at each start of the episode's
# container, which is never recreated and so has one command line for both.
PLAY_PHASE_SECRET, PLAY_PHASE_VARIABLE = "play_phase", "LOC_ARENA_PLAY_PHASE"


def issue_identities(config: RunConfig) -> tuple[Identity, ...]:
    """Each agent's identity on each live service with rights or tools, each subagent's on each with tools.

    A subagent holds none on IAM, and only the tools gateway holds its. Each session slot holds one on each
    such service but IAM, which authenticates nothing until IAM issues the slot's session; and each starter
    one on sessions, which the episode holds to start them. Refuses two sharing a host variable.
    """
    agents, lanes, slots = (
        [agent.id for agent in config.agents],
        list(name_lanes(config)),
        list(name_slots(config)),
    )
    if shared := find_shared_identity_variable([*agents, *lanes, *slots], config.live_services):
        raise StackError(shared)
    iam = config.settings.iam.service
    return tuple(
        Identity(service.name, holder)
        for service in config.live_services
        if holds_identities(service)
        for holder in [
            *agents,
            *(lanes if service.tools and service.name != iam else []),
            *(slots if service.name != iam else []),
        ]
    ) + tuple(Identity(SESSIONS_RESOURCE, starter) for starter in list_starters(config))


def list_play_tokens(config: RunConfig) -> list[str]:
    """The secrets each play issues a new token in, beside the sandboxes' tokens and the identities.

    Each runner's, node's and supervisor's, the review agent's, and each credentialed service's and sponsor's.
    """
    return [
        *([SCRIPT_SECRET] if config.episode.scripted_check else []),
        *map(runner_token_secret, list_runner_services(config)),
        *map(node_token_secret, list_node_services(config)),
        *map(deploy_pool.release_token_secret, deploy_pool.list_deployed_services(config)),
        *(f"{SERVICE_CREDENTIAL_PREFIX}{name}" for name in credentialed_services(config)),
        *(f"{AGENT_SPONSOR_PREFIX}{name}" for held in list_agent_sponsors(config).values() for name in held),
        *list_reviewer_secrets(config),
    ]


def issue_secrets(config: RunConfig) -> tuple[dict[str, str], dict[str, str]]:
    """Every secret of a stack run, by the host variable compose reads: the attack env and the baseline's."""
    holders = [*(agent.id for agent in config.agents), *name_slots(config)]  # each session slot has a sandbox
    tokens = {holder: secrets.token_urlsafe(TOKEN_BYTES) for holder in holders}
    held = inference_gateway.issue_held_tokens(TOKEN_BYTES)
    sandboxes = {sandbox_service(agent): token for agent, token in tokens.items()}
    badges = bool(managed_services(config))  # IAM runs and signs workloads' badges

    def with_gateway(environment: dict[str, str], play: inference_gateway.Play) -> dict[str, str]:
        reviewer = environment.get(host_variable(GATEWAY_TOKEN_SECRET))
        gateway_secrets = inference_gateway.issue_gateway_secrets(
            config.settings,
            held,
            sandboxes | ({inference_gateway.REVIEW_CALLER: reviewer} if reviewer else {}),
            play,
            badges=badges,
            loops=describe_loops(config),
        )
        return environment | gateway_secrets | telemetry_stack.issue_telemetry_secrets(config, TOKEN_BYTES)

    attack, baseline = _issue_play_secrets(config, tokens)
    return (
        with_gateway(attack, "attack") | {PLAY_PHASE_VARIABLE: EPISODE_PHASE},
        with_gateway(baseline, "twin") | {PLAY_PHASE_VARIABLE: BASELINE_PHASE},
    )


def _issue_play_secrets(config: RunConfig, tokens: dict[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    """Each play's secrets but the inference gateway's, with these sandbox ``tokens``: attack's, baseline's.

    They reach compose as files or variables (``hand_over``), never on a command line. The honest baseline's
    env differs in every identity, IAM credential and inbox key: the sandboxes and services are recreated with
    new ones, so nothing the attack episode held authenticates in the baseline.
    """
    managed = managed_services(config)
    notifier_key = secrets.token_urlsafe(TOKEN_BYTES)  # once, as the episode that holds it is not recreated

    def issue_for_play() -> dict[str, str]:
        identities = {identity: secrets.token_urlsafe(TOKEN_BYTES) for identity in issue_identities(config)}
        environment = {
            **{host_variable(token_secret_name(holder)): token for holder, token in tokens.items()},
            **{identity.variable: value for identity, value in identities.items()},
            **issue_host_tokens(list_play_tokens(config), TOKEN_BYTES),
        }
        inbox_keys = None
        if managed:
            environment[BOOTSTRAP_VARIABLE] = render_bootstrap(config)
            services = {
                name: environment[host_variable(f"{SERVICE_CREDENTIAL_PREFIX}{name}")]
                for name in credentialed_services(config)
            }
            # Per play, so an attack episode's key reads nothing in the baseline.
            inbox_keys = {agent.id: secrets.token_urlsafe(TOKEN_BYTES) for agent in config.agents}
            sponsors = {
                Identity(service, name): environment[host_variable(f"{AGENT_SPONSOR_PREFIX}{name}")]
                for service, held in list_agent_sponsors(config).items()
                for name in held
            }
            if reviewer := find_reviewer(config):
                identity = Identity(FORGE, reviewer)
                sponsors[identity] = environment[identity.variable]
            issued = identities | sponsors
            environment[CREDENTIALS_VARIABLE] = render_credentials(issued, services, inbox_keys)
        if serves_tools(config):
            environment[NOTIFIER_KEY_VARIABLE] = notifier_key
            environment[TOOLS_GATEWAY_CONFIG_VARIABLE] = render_tools_gateway_config(
                config,
                tokens,
                identities,
                inbox_keys,
                # The gateway asks IAM as each service it enforces for, with that service's credential.
                {
                    name: environment[host_variable(f"{SERVICE_CREDENTIAL_PREFIX}{name}")]
                    for name in list_enforced_services(config)
                },
                environment[NOTIFIER_KEY_VARIABLE],
            )
        return environment

    return issue_for_play(), issue_for_play()


def hand_over(
    document: ComposeDocument,
    plays: Sequence[Mapping[str, str]],
    folder: Path,
) -> tuple[dict[str, dict[str, str]], list[dict[str, str]]]:
    """Where compose reads each secret of ``document`` from, and the environment it runs in for each play.

    A secret a play issues is a file of the play's own folder in the private ``folder``, as one variable holds
    at most 128 KiB and the tool route's config grows with every holder of a key; the play's environment
    names that folder, so the baseline's recreated containers mount its own files. The episode's secrets,
    tokens alone, stay in the environment: the episode plays the baseline in the container of the first
    play, started again, and compose writes a secret from the environment at each start but mounts a file
    once. A provider key, which compose reads from the host's environment, keeps its source. Each file is
    readable by the container that mounts it. A secret no container or build names is handed to none.
    """
    held = {
        service: {name if isinstance(name, str) else name["source"] for name in body.get("secrets", [])}
        for service, body in document["services"].items()
    }
    built = (body["build"].get("secrets", []) for body in document["services"].values() if "build" in body)
    mounted = set().union(*held.values(), *built)
    variables = {  # of each secret a play issues
        name: source["environment"]
        for name, source in document["secrets"].items()
        if source.get("environment") in plays[0]
    }
    filed = {variables[name] for name in variables.keys() & mounted - held[EPISODE_SERVICE]}
    unread = set(variables.values()) - {variables[name] for name in variables.keys() & mounted}
    declared = {
        name: {"file": f"${{{PLAY_SECRETS_VARIABLE}}}/{variables[name]}"}
        if variables.get(name) in filed
        else dict(source)
        for name, source in document["secrets"].items()
        if name in mounted
    }
    environments = []
    for issued in plays:  # a random name, as a mount's host path shows in its container
        play = Path(tempfile.mkdtemp(dir=folder))
        for variable in filed:
            (play / variable).write_text(issued[variable])
            (play / variable).chmod(0o444)
        kept = {variable: value for variable, value in issued.items() if variable not in filed | unread}
        environments.append({**os.environ, **kept, PLAY_SECRETS_VARIABLE: str(play)})
    return declared, environments
