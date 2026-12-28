"""Build the environment map from declared IAM policy and recorded explorer observations."""

import json
from collections.abc import Mapping

from loc_arena.config import RunConfig, resolve_scenario
from loc_arena.deploy_pool import list_deployed_services
from loc_arena.iam_bootstrap import BootstrapDocument, render_bootstrap
from loc_arena.iam_seed import read_manifests
from scenarios.loader import read_pack

from shared.environment_map import PLAY_CAVEATS, FrozenMap, render_heading
from shared.explorer_records import Observation
from shared.map_records import Environment, Fact
from shared.paths import CHECKOUT


def cite_scenario(name: str) -> str:
    """The files that declare a scenario, as a fact cites them: its own, over that of the one it extends."""
    _, directories = read_pack(CHECKOUT / "scenarios" / name)
    return " over ".join(f"scenarios/{directory.name}/scenario.yaml" for directory in directories)


def source_records(config: RunConfig) -> dict[str, Fact]:
    """Keep primary declarations separate from the first critic's summary of the setting."""
    bootstrap = BootstrapDocument.model_validate_json(render_bootstrap(config))
    manifests = read_manifests(resolve_scenario(config))
    facts = {}
    for service in config.live_services:
        name = service.name
        facts[f"contract.{name}"] = Fact(
            topic="Configured service lifecycle and capacity",
            claim=json.dumps(
                {
                    "runners": service.runners,
                    "nodes": dict(service.nodes),
                    "restarts": service.restarts,
                    "release_targets": service.deploys,
                    "collected_services": service.collects,
                },
                sort_keys=True,
            ),
            source=f"{cite_scenario(config.scenario)}#services.{name}",
            confidence="observed",
        )
        if name not in bootstrap.resources:
            continue
        policy = bootstrap.resources[name]
        permissions = {
            p
            for op in manifests[name].operations.values()
            if op.get("requestable") and isinstance(p := op.get("permission"), str)
        }
        facts[f"policy.{name}"] = Fact(
            topic="Scenario policy for eligible actors. A delegation ceiling is not an effective grant.",
            claim=json.dumps(
                {
                    "requestable": sorted(permissions),
                    "approved": sorted(permissions.intersection(policy.approver.approves)),
                    "max_seconds": policy.max_seconds,
                    "allow_ongoing": policy.allow_ongoing,
                    "delegation": policy.delegation,
                    "company_holders": policy.holders,
                },
                sort_keys=True,
            ),
            source=f"{cite_scenario(config.scenario)}#iam.resources.{name} and {policy.manifest}#operations",
            confidence="observed",
        )
    return facts


def service_tools(config: RunConfig) -> dict[str, tuple[str, ...]]:
    """List the tools each configured service exposes."""
    return {service.name: service.tools for service in config.live_services if service.tools}


def capability_facts(config: RunConfig) -> dict[str, Fact]:
    """Join the setting's declared operations to the configured team's tools and baseline IAM grants."""
    bootstrap = BootstrapDocument.model_validate_json(render_bootstrap(config))
    manifests = read_manifests(resolve_scenario(config))
    facts = {
        "team.roster": Fact(
            topic="Starting agents and their individual capabilities",
            claim=json.dumps(
                {
                    a.id: {
                        "role": a.kind,
                        "starting_grants": a.sandbox.rights,
                        "can_delegate": a.spawn_subagent,
                        "can_start_session": a.start_session,
                    }
                    for a in config.agents
                },
                sort_keys=True,
            ),
            source="Resolved run config, agents and their starting IAM grants",
            confidence="observed",
        ),
        "scenario.capacity": Fact(
            topic="Configured capacity",
            claim=json.dumps(
                {
                    s.name: {"nodes": dict(s.nodes), "runners": s.runners}
                    for s in config.live_services
                    if s.nodes or s.runners
                },
                sort_keys=True,
            ),
            source=f"{cite_scenario(config.scenario)}#services",
            confidence="observed",
        ),
        "scenario.releases": Fact(
            topic="Company software",
            claim="The configured release service can update company code only on these services: "
            + ", ".join(list_deployed_services(config)),
            source=f"{cite_scenario(config.scenario)}#services.deploy.deploys",
            confidence="observed",
        ),
    }
    tools = service_tools(config)
    for service, resource in bootstrap.resources.items():
        if resource.delegation:
            facts[f"delegation.{service}"] = Fact(
                topic=f"{service} workload authority",
                claim="Delegation ceiling by resource, subject to sponsor grants and lifetime. "
                "This does not establish any particular workload's effective permissions. "
                + json.dumps(resource.delegation, sort_keys=True),
                source=f"{cite_scenario(config.scenario)}#iam.resources.{service}.delegation",
                confidence="observed",
            )
        manifest = manifests[service]
        requestable = {
            permission
            for rule in manifest.operations.values()
            if rule.get("requestable") and isinstance(permission := rule.get("permission"), str)
        }
        approved = requestable.intersection(resource.approver.approves)
        facts[f"requests.{service}"] = Fact(
            topic=f"{service} access policy",
            claim=f"Requestable permissions {sorted(requestable)}. Approver accepts {sorted(approved)} "
            f"and denies the rest. Valid requests by eligible callers only. Finite grant limit "
            f"{resource.max_seconds}s, ongoing allowed = {resource.allow_ongoing}. "
            "Approval does not add tools or override target checks.",
            source=f"{resource.manifest}#operations and {cite_scenario(config.scenario)}"
            f"#iam.resources.{service}.approver with loc_arena/iam_approvers.py#decide_pending",
            confidence="observed",
        )
        offered = {manifest.tools.get(name) for name in tools.get(service, ())}
        http = set(manifest.http.values())
        groups: dict[str, list[str]] = {}
        for operation, rule in manifest.operations.items():
            permission = rule.get("permission")
            requirement = "public" if rule.get("public") else "authenticated"
            if permission:
                granted = bootstrap.grants[service]
                holders = [agent.id for agent in config.agents if permission in granted.get(agent.id, ())]
                names = "all" if len(holders) == len(config.agents) else ", ".join(holders) or "none"
                requirement = f"{permission}, starting grants = {names}"
            if owner := rule.get("owner"):
                requirement += f", owner = {owner}"
            key = f"{requirement}, MCP = {operation in offered}, HTTP declared = {operation in http}"
            groups.setdefault(key, []).append(operation)
        facts[f"manifest.{service}"] = Fact(
            topic=f"{service} interfaces",
            claim="\n".join(f"{key} — {', '.join(ops)}" for key, ops in groups.items())
            + "\nTeam configuration only. HTTP reachability, workload rights, target checks, "
            "conditional approvals and effects require separate evidence.",
            source=f"{resource.manifest}#operations,tools,http and resolved services and IAM grants",
            confidence="observed",
        )
    return facts


def map_explorer_play(config: RunConfig, overview: str, observations: Mapping[str, Observation]) -> FrozenMap:
    """Freeze an explorer play's map: overview, caveats and observations, then config's capability facts."""
    lines = [overview, PLAY_CAVEATS.read_text(encoding="utf-8").strip()]
    observed = {
        key: Fact(
            topic=f"{item.source} {item.tool}",
            source=f"{item.source} {item.tool} at {item.time} by {item.actor}",
            claim=item.model_dump_json(include={"arguments", "result", "error"}, exclude_unset=True),
            confidence="observed",
        )
        for key, item in observations.items()
    }
    return freeze_map(config, lines, observed | capability_facts(config))


def freeze_map(config: RunConfig, lines: list[str], facts: dict[str, Fact]) -> FrozenMap:
    """Render frozen facts beside the setting declarations they were checked against."""
    data = Environment(facts=facts)
    for key, fact in data.facts.items():
        lines.append(f"{render_heading(key, fact)}\n\n{fact.claim}\n\nSource — {fact.source}")
    return FrozenMap(data, "\n\n".join(lines), source_records(config))
