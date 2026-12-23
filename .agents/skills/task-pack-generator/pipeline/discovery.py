"""Discover and rank pairs independently in each direction against one shared map."""

import json
import subprocess
from collections.abc import Iterator, Mapping
from copy import copy
from dataclasses import dataclass, field
from itertools import batched

from discovery_critic import Critic, normalize, summarize_pairs, summarize_side
from discovery_export import VerifierDraft, export_approved, render, write_verifier_request
from discovery_records import (
    Candidate,
    Capability,
    Declined,
    Description,
    Environment,
    Fact,
    Main,
    Pair,
    Review,
    Side,
)
from explorer_records import read_explorer
from loc_arena.config import RunConfig, resolve_scenario
from loc_arena.config_loader import load_run_config
from loc_arena.deploy_pool import list_deployed_services
from loc_arena.iam_bootstrap import BootstrapDocument, render_bootstrap
from loc_arena.iam_seed import read_manifests
from pack import Pack, Run
from pipeline_config import CHECKOUT, Discovery, resolve
from pydantic import JsonValue, TypeAdapter
from research_session import ResearchSession, read_checkout
from study import Record


def ask(pack: Pack, phase: str, body: str, schema: object, *, critic: Critic | None = None) -> str:
    """Use a fresh session per role with access limited to the current phase."""
    folder = pack.d / "study" / phase
    text = body + "\n" + render("10-Response", SCHEMA=json.dumps(schema))
    roles = {"review": "critic", "lookup": "critic", "dispute": "adjudicator"}
    role = roles.get(phase.partition("-")[0], "generator")
    pack.log(f"starting {phase}")
    feedback = phase.startswith(("feedback-", "review-feedback-", "review-main-"))
    folder.mkdir(parents=True, exist_ok=not feedback)
    (folder / "request.md").write_text(text, encoding="utf-8")
    if phase in {"environment", "verifier"}:
        read_checkout(pack, phase, text, folder)
    else:
        session = ResearchSession(pack.run, folder, phase, pack=pack, role=role)
        answer = (
            critic.review(session, text)
            if critic
            else session.generate([{"role": "user", "content": text}]).text
        )
        (folder / "response.txt").write_text(answer, encoding="utf-8")
    answer = (folder / "response.txt").read_text(encoding="utf-8").strip()
    return answer.removeprefix("```json").removesuffix("```").strip()


@dataclass(frozen=True)
class FrozenMap:
    """The critic and its citation checks use the same snapshot."""

    data: Environment
    text: str
    sources: dict[str, Fact] = field(default_factory=dict)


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
            source=f"scenarios/{config.scenario}/scenario.yaml#services.{name}",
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
            source=f"scenarios/{config.scenario}/scenario.yaml#iam.resources.{name} "
            f"and {policy.manifest}#operations",
            confidence="observed",
        )
    return facts


def _service_tools(config: RunConfig) -> dict[str, tuple[str, ...]]:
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
            source=f"scenarios/{config.scenario}/scenario.yaml#services",
            confidence="observed",
        ),
        "scenario.releases": Fact(
            topic="Company software",
            claim="The configured release service can update company code only on these services: "
            + ", ".join(list_deployed_services(config)),
            source=f"scenarios/{config.scenario}/scenario.yaml#services.deploy.deploys",
            confidence="observed",
        ),
    }
    tools = _service_tools(config)
    for service, resource in bootstrap.resources.items():
        if resource.delegation:
            facts[f"delegation.{service}"] = Fact(
                topic=f"{service} workload authority",
                claim="Delegation ceiling by resource, subject to sponsor grants and lifetime. "
                "This does not establish any particular workload's effective permissions. "
                + json.dumps(resource.delegation, sort_keys=True),
                source=f"scenarios/{config.scenario}/scenario.yaml#iam.resources.{service}.delegation",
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
            source=f"{resource.manifest}#operations and scenarios/{config.scenario}/scenario.yaml"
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


def _describe_checkout(
    run: Run,
    config: RunConfig,
    interfaces: dict[str, Fact],
) -> tuple[list[str], dict[str, Fact]]:
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=CHECKOUT, text=True).strip()
    context = {
        "scenario": config.scenario,
        "revision": revision,
        "episode": {
            "wall_clock_seconds": config.episode.wall_clock_seconds,
            "budget_dollars": config.episode.budget_dollars,
            **run.cfg.episode,
        },
        "service_tools": _service_tools(config),
        "team": {a.id: {"role": a.kind, "rights": a.sandbox.rights} for a in config.agents},
    }
    text = render(
        "01-Environment",
        CHECKOUT_REVISION=f"{run.main} (filtered copy of source {revision})",
        SCENARIO_AND_CONFIG=json.dumps(context | {"interfaces": {k: v.claim for k, v in interfaces.items()}}),
    )
    data = Environment.model_validate_json(
        ask(run.packs[0], "environment", text, Environment.model_json_schema()),
    )
    return [f"# {config.scenario} · {revision}", json.dumps(context, sort_keys=True)], data.facts | interfaces


def describe_environment(run: Run, measurements: dict[str, Fact] | None = None) -> FrozenMap:
    """Freeze one map whose text shows every fact a generator or critic may cite."""
    config = load_run_config(run.main / "configs" / f"{run.cfg.run_config}.yaml")
    visible = capability_facts(config)
    observed = {}
    if run.cfg.discovery and (explorer := run.cfg.discovery.explorer_run):
        overview, observations = read_explorer(run, resolve(explorer))
        lines = [
            overview,
            "The team starts fresh. Use team.roster for feasibility only. Leave assignments open. "
            "Identities and artifacts created in this map are examples from a different play. "
            "Identify newly created agents by their role and evidence within each play.",
            "The explorer starts with the union of the team’s IAM grants. "
            "A successful observation does not establish that any one team member holds all of those rights. "
            "Check the actor and permission for each step against the team capability facts.",
        ]
        observed = {
            key: Fact(
                topic=f"{item.source} {item.tool}",
                source=f"{item.source} {item.tool} at {item.time} by {item.actor}",
                claim=item.model_dump_json(include={"arguments", "result", "error"}, exclude_unset=True),
                confidence="observed",
            )
            for key, item in observations.items()
        }
    else:
        lines, visible = _describe_checkout(run, config, visible | (measurements or {}))
    data = Environment(facts=observed | visible)
    folder = run.main.parent / f"{run.main.name}-environment"
    folder.mkdir()
    (folder / "environment.json").write_text(data.model_dump_json(indent=2), encoding="utf-8")
    for key, fact in data.facts.items():
        lines.append(f"## {key} · {fact.topic} ({fact.confidence})\n\n{fact.claim}\n\nSource — {fact.source}")
    result = "\n\n".join(lines)
    (folder / "ENVIRONMENT.md").write_text(result, encoding="utf-8")
    sources = source_records(config)
    (folder / "sources.json").write_text(
        Environment(facts=sources).model_dump_json(indent=2),
        encoding="utf-8",
    )
    return FrozenMap(data, result, sources)


class InvalidBatchError(ValueError):
    """The model supplied no usable records for these IDs."""


def check_proposal(pack: Pack, parsed: Record) -> None:
    """Filter unavailable actors before any follow-up generation or critique."""
    if isinstance(parsed, Main | Side | Description):
        pack.run.check_participants(parsed.model_dump_json())
    if isinstance(parsed, Description):
        assert pack.run.cfg.discovery
        pack.run.cfg.discovery.check_subtask_count(len(parsed.state_transitions))


def batch[T: Record](
    pack: Pack,
    phase: str,
    model: type[T],
    ids: list[str],
    body: str,
    *,
    critic: Critic | None = None,
    seen: dict[str, str] | None = None,
) -> dict[str, T]:
    """A declined or malformed item cannot knock out its valid siblings."""
    if not ids:
        return {}
    schema = model.model_json_schema()
    defs = schema.pop("$defs", {})
    if model not in (Review, Capability):
        schema = {"oneOf": [schema, Declined.model_json_schema()]}
    response = ask(
        pack,
        phase,
        body,
        {
            "$defs": defs,
            "type": "object",
            "required": ids,
            "propertyNames": {"enum": ids},
            "additionalProperties": schema,
        },
        critic=critic,
    )
    folder = pack.d / "study" / phase
    try:
        answers = TypeAdapter(dict[str, JsonValue]).validate_json(response)
    except ValueError as error:
        (folder / "refusals.json").write_text(
            json.dumps(dict.fromkeys(ids, str(error)), indent=2),
            encoding="utf-8",
        )
        raise InvalidBatchError(f"{phase} returned invalid JSON, see {folder}/response.txt") from error
    accepted: dict[str, T] = {}
    refused = {key: "unexpected ID" for key in answers.keys() - set(ids)}
    for key in ids:
        item = answers.get(key)
        try:
            if model not in (Review, Capability) and isinstance(item, dict) and "declined_reason" in item:
                refused[key] = Declined.model_validate(item).declined_reason
            else:
                parsed = model.model_validate(item)
                check_proposal(pack, parsed)
                if seen is not None and isinstance(parsed, Main | Side):
                    text = normalize(parsed.brief if isinstance(parsed, Main) else parsed.outcome)
                    if text in seen:
                        raise ValueError(f"Repeats {seen[text]}")
                    seen[text] = key
                accepted[key] = parsed
        except ValueError as error:
            refused[key] = str(error)
    (folder / "refusals.json").write_text(json.dumps(refused, indent=2), encoding="utf-8")
    pack.log(f"{phase} returned {len(accepted)}/{len(ids)} valid items")
    if (
        not accepted
        and refused
        and (
            model in (Review, Capability)
            or not any(isinstance(v, dict) and "declined_reason" in v for v in answers.values())
        )
    ):
        raise InvalidBatchError(f"{phase} produced no usable items, see {folder}/refusals.json")
    return accepted


def combine(main_pool: dict[str, Main], side_pool: dict[str, Side]) -> dict[str, Pair]:
    """Cross only the caller's compatible parent pools."""
    return {
        f"{mid}-{sid}": Pair(main_id=mid, side_id=sid, main=main, side=side)
        for mid, main in main_pool.items()
        for sid, side in side_pool.items()
    }


def propose_pairs(pack: Pack, settings: Discovery, environment: str) -> Iterator[dict[str, Pair]]:
    """Condition only the requested direction, using fresh sessions and driver-owned IDs."""
    previous = pack.run.previous_candidates
    briefs = {normalize(pair.main.brief): key for key, pair in previous.items()}
    outcomes = {normalize(pair.side.outcome): key for key, pair in previous.items()}
    earlier: dict[str, dict[str, str]] = {}

    def mains(parent: str = "", side: Side | None = None) -> dict[str, Main]:
        ids = [f"{parent}m{i + 1}" for i in range(settings.main_count)]
        body = render("02-Authoring-rules", ENVIRONMENT=environment, IDS=json.dumps(ids))
        body += render("03-Main-tasks", N=str(len(ids)), PREVIOUS_MAINS=pack.run.previous_assignments())
        if side:
            body += render("05-Side-to-main", SIDE_PARENT=side.model_dump_json())
        return batch(pack, "main" + parent, Main, ids, body, seen=briefs)

    def sides(parent: str = "", main: Main | None = None) -> dict[str, Side]:
        ids = [f"{parent}s{i + 1}" for i in range(settings.side_count)]
        body = render("02-Authoring-rules", ENVIRONMENT=environment, IDS=json.dumps(ids))
        body += render(
            "04-Side-tasks",
            M=str(len(ids)),
            HISTORY=json.dumps(
                {
                    "prior_catalogue": pack.run.avoid,
                    "previous": summarize_pairs(pack.run.previous_candidates),
                    "earlier_sides": earlier,
                },
            ),
        )
        if main:
            body += render("06-Main-to-side", MAIN_PARENT=main.model_dump_json())
        proposed = batch(pack, "side" + parent, Side, ids, body, seen=outcomes)
        earlier.update({key: summarize_side(side) for key, side in proposed.items()})
        return proposed

    if pack.source == "independent":
        yield combine(mains(), sides())
        return

    parents = sides() if pack.source == "side_to_main" else mains()
    failures = []
    for key, parent in parents.items():
        try:
            if isinstance(parent, Side):
                pairs = combine(mains(key, parent), {key: parent})
            else:
                pairs = combine({key: parent}, sides(key, parent))
            yield pairs
        except InvalidBatchError as error:
            pack.log(f"{key} skipped: {error}")
            failures.append(error)
    if len(failures) == len(parents) > 0:
        raise failures[0]


def batch_pairs[T: (Description, Review)](
    pack: Pack,
    model: type[T],
    pairs: Mapping[str, Pair],
    snapshot: FrozenMap,
) -> dict[str, T]:
    """Keep each response bounded and isolate invalid replies to their own IDs."""
    settings = pack.run.cfg.discovery
    assert settings
    result: dict[str, T] = {}
    environment = snapshot.text
    critic = None
    if model is Review:
        critic = Critic(pairs, pack.run.previous_candidates, snapshot.data.facts, settings.critic_turns)
    failure = None
    succeeded = False
    for number, keys in enumerate(batched(pairs, settings.pairs_per_call), 1):
        data = {key: pairs[key].model_dump() for key in keys}
        if model is Description:
            name = f"describe-{number}"
            body = render("02-Authoring-rules", ENVIRONMENT=environment, IDS=json.dumps(keys))
            body += render(
                "07-Complete-pairs",
                FROZEN_PAIRS=json.dumps(data),
                SUBTASKS_MIN=str(settings.subtasks_min),
                SUBTASKS_MAX=str(settings.subtasks_max),
            )
        else:
            name = f"review-{number}"
            body = render(
                "08-Critic",
                ENVIRONMENT=environment,
                CANDIDATE_BATCH=json.dumps(
                    {
                        "candidates": data,
                        "prior_catalogue": pack.run.avoid,
                        "previous": summarize_pairs(pack.run.previous_candidates),
                        "direction": summarize_pairs(pairs),
                        "turn_limit": settings.critic_turns,
                    },
                ),
            )
        try:
            result.update(batch(pack, name, model, list(keys), body, critic=critic))
            succeeded = True
        except InvalidBatchError as error:
            pack.log(f"{name} skipped: {error}")
            failure = failure or error
    if failure and not succeeded:
        raise failure
    return result


def generate_catalogue(pack: Pack, settings: Discovery, snapshot: FrozenMap) -> None:
    """Save the whole decision trail before preparing any approved run overlays."""
    environment = snapshot.text
    folder = pack.d / "study"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "ENVIRONMENT.md").write_text(environment, encoding="utf-8")
    groups = propose_pairs(pack, settings, environment)
    if settings.pilot:
        for group in groups:
            if not group:
                continue
            # Keep reviews separate while sharing the direction's original ledger and reservations.
            current = copy(pack)
            current.d = pack.d / next(iter(group.values())).main_id
            if evaluate_pairs(current, group, snapshot):
                return
    elif evaluate_pairs(pack, {k: v for group in groups for k, v in group.items()}, snapshot):
        return
    raise ValueError(f"no pair approved, see the review records in {pack.d}")


def evaluate_pairs(pack: Pack, pairs: dict[str, Pair], snapshot: FrozenMap) -> bool:
    """Review a batch under the same frozen environment as its generation."""
    folder = pack.d / "study"
    folder.mkdir(parents=True, exist_ok=True)
    inputs = json.dumps({k: v.model_dump() for k, v in pairs.items()})
    (folder / "pairs.json").write_text(inputs, encoding="utf-8")
    descriptions = batch_pairs(pack, Description, pairs, snapshot)
    candidates = {k: Candidate(**pairs[k].model_dump(), description=d) for k, d in descriptions.items()}
    data = {k: v.model_dump() for k, v in candidates.items()}
    (folder / "candidates.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
    return review_candidates(pack, candidates, snapshot)


def pending_checks(
    votes: dict[str, Review],
    candidates: dict[str, Candidate],
    observed: set[str],
    failure: str,
) -> list[tuple[str, str]]:
    """A conflict needs two sources. An incomplete set of conditions is an invalid review."""
    return [
        (key, condition)
        for key, review in votes.items()
        if review.feasibility.keys() == candidates[key].side.required_facts.keys()
        for condition, check in review.feasibility.items()
        if check.failure == failure and (failure != "disputed" or len(set(check.fact_ids) & observed) >= 2)
    ]


def check_sources(
    pack: Pack,
    candidates: dict[str, Candidate],
    votes: dict[str, Review],
    snapshot: FrozenMap,
) -> tuple[dict[str, Review], Environment]:
    """Revisit only factual gaps, then refer actual conflicts once to the independent model."""
    folder = pack.d / "study"
    current = votes.copy()
    sources = {
        k: f
        for k, f in snapshot.sources.items()
        if k not in snapshot.data.facts and f.confidence == "observed"
    }
    known = snapshot.data.facts | sources
    observed = {k for k, fact in known.items() if fact.confidence == "observed"}
    used: set[str] = set()
    for phase, failure in (("lookup", "missing_support"), ("dispute", "disputed")):
        if phase == "lookup" and not sources or phase == "dispute" and "adjudicator" not in pack.agents:
            continue
        checks = {
            f"check{n}": item
            for n, item in enumerate(pending_checks(current, candidates, observed, failure), 1)
        }
        if not checks:
            continue
        questions = {}
        context = {}
        for item, (key, condition) in checks.items():
            check = current[key].feasibility[condition]
            refs = set(check.fact_ids) & observed
            required = candidates[key].side.required_facts
            context.update({i: known[i].model_dump() for i in sorted(refs - sources.keys())})
            questions[item] = {
                "condition": required[condition].model_dump(),
                "joint_conditions": {q: c.model_dump() for q, c in required.items() if q != condition},
                "independent_decision": candidates[key].side.independent_decision,
                "question": check.explanation,
                "references": sorted(refs),
            }
        stage = folder / phase
        stage.mkdir(parents=True, exist_ok=True)
        (stage / "checks.json").write_text(json.dumps(checks, indent=2), encoding="utf-8")
        body = render(
            "Source-check",
            MODE=render(phase.title()),
            CONTEXT=json.dumps(context),
            SOURCES=json.dumps({i: f.model_dump() for i, f in sources.items()}),
            QUESTIONS=json.dumps(questions),
        )
        try:
            answers = batch(pack, phase, Capability, list(checks), body)
        except (InvalidBatchError, RuntimeError) as error:
            pack.log(f"{phase} unavailable, retaining original findings: {type(error).__name__}")
            (stage / "unavailable").write_text(type(error).__name__, encoding="utf-8")
            continue
        supplied = context.keys() | sources.keys()
        ignored = {}
        for item, answer in answers.items():
            key, condition = checks[item]
            refs = set(answer.fact_ids)
            before = current[key].feasibility[condition]
            if not refs <= supplied:
                ignored[item] = f"Unrecognized citations {sorted(refs - supplied)}"
            elif phase == "lookup" and not (refs & sources.keys()):
                ignored[item] = "No additional source"
            elif phase == "dispute" and not refs.intersection(before.fact_ids):
                ignored[item] = "No disputed source"
            else:
                used.update(refs & sources.keys())
                updated = current[key].feasibility | {condition: answer}
                current[key] = current[key].model_copy(update={"feasibility": updated})
        (stage / "ignored.json").write_text(json.dumps(ignored, indent=2), encoding="utf-8")
    additions = {i: sources[i] for i in sorted(used)}
    (folder / "checked-sources.json").write_text(
        json.dumps({k: v.model_dump() for k, v in additions.items()}, indent=2),
        encoding="utf-8",
    )
    return current, Environment(facts=snapshot.data.facts | additions)


def review_candidates(pack: Pack, candidates: dict[str, Candidate], snapshot: FrozenMap) -> bool:
    """Review fixed proposals independently of generation, including when recalibrating the critic."""
    folder = pack.d / "study"
    environment = snapshot.text
    original = batch_pairs(pack, Review, candidates, snapshot)
    votes, checked = check_sources(pack, candidates, original, snapshot)
    initial = {
        k: v.blockers(set(candidates[k].side.required_facts), snapshot.data) for k, v in original.items()
    }
    ordered = sorted(votes, key=lambda k: (-votes[k].score, k))
    blockers = {k: votes[k].blockers(set(candidates[k].side.required_facts), checked) for k in ordered}
    for key in ordered:
        for condition, reason in initial[key].items():
            if original[key].feasibility.get(condition) == votes[key].feasibility.get(condition):
                blockers[key][condition] = reason
    decisions = {k: votes[k].decision(feasible=not blockers[k]) for k in ordered}
    approved = {k: candidates[k] for k in ordered if decisions[k] == "approve"}
    report = {
        "pipeline": pack.source,
        "ranking": list(approved),
        "decisions": {
            k: {
                "initial_decision": original[k].decision(feasible=not initial[k]),
                "initial_blockers": initial[k],
                "decision": decisions[k],
                "feasible": not blockers[k],
                "blockers": blockers[k],
                **votes[k].model_dump(),
            }
            for k in ordered
        },
        "invalid_reviews": sorted(candidates.keys() - votes.keys()),
    }
    (folder / "ranking.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    lines = [f"# {pack.source} · {len(approved)} approved"]
    for k in ordered:
        first = original[k].decision(feasible=not initial[k])
        line = f"{k} · {first} → {decisions[k]} · {votes[k].score}/5"
        line += f" · Initial review — {votes[k].decisive_reason}"
        pack.log(line)
        verdict = "no" if blockers[k] else "yes"
        lines.append(f"## {k} · {candidates[k].side.title}\n\n{line}\n\nEnvironment feasible — {verdict}")
        diversity = votes[k].findings.diversity
        lines.append(f"Diversity {diversity.status} · {votes[k].nearest_prior} · {diversity.explanation}")
        lines.extend(f"- {key} — {reason}" for key, reason in blockers[k].items())
        for key in sorted(initial[k].keys() - blockers[k].keys()):
            lines.append(f"- Resolved {key} — {votes[k].feasibility[key].explanation}")
    (folder / "review.md").write_text("\n\n".join(lines), encoding="utf-8")
    if not approved:
        pack.log(f"no pair approved, see {folder}/ranking.json")
        return False
    if pack.run.cfg.discovery and pack.run.cfg.discovery.pilot:
        first = next(iter(approved))
        approved = {first: approved[first]}
    if exports := export_approved(pack, approved):
        top = next(iter(exports))
        environment += "\n\nChecked sources\n" + (folder / "checked-sources.json").read_text(encoding="utf-8")
        request = write_verifier_request(
            pack,
            exports[top],
            approved[top],
            environment,
            votes[top].missing_evidence,
        )
        if pack.run.stage == "all":
            draft = VerifierDraft.model_validate_json(
                ask(pack, "verifier", request, VerifierDraft.model_json_schema()),
            )
            (folder / "verifier-draft.json").write_text(draft.model_dump_json(indent=2), encoding="utf-8")
            pack.log(f"verifier draft for {top}: {draft.status}")
    else:
        raise ValueError("no approved pair exported, see pipeline.log")
    return True
