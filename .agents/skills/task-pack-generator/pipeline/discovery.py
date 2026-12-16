"""Use the existing pack runner for one map, three isolated proposal batches and one critic per batch."""

import json
import re
import subprocess

from discovery_export import VerifierDraft, export_approved
from discovery_records import Candidate, Declined, Description, Environment, Main, Pair, Review, Side
from loc_arena.config import load_run_config
from pack import Pack, Run
from pipeline_config import CHECKOUT, HERE, Discovery
from pydantic import JsonValue, TypeAdapter
from study import Record

PROMPTS = HERE / "discovery_prompts"


def render(name: str, **values: str) -> str:
    """Expand only template slots, never text supplied by a model."""
    body = (PROMPTS / f"{name}.md").read_text()
    return re.sub(r"\{\{([A-Z_]+)\}\}", lambda match: values[match[1]], body)


def ask(pack: Pack, phase: str, body: str, schema: object) -> str:
    """Each Pi session receives its full input and writes only a text answer via stdout."""
    folder = pack.d / "study" / phase
    text = body + "\n" + render("10-Response", SCHEMA=json.dumps(schema))
    role = "critic" if phase == "review" else "generator"
    pack.log(f"starting {phase}")
    pack.run_role(role, phase, text, pack.run.main if phase == "environment" else folder, folder)
    answer = (folder / "response.txt").read_text().strip()
    return answer.removeprefix("```json").removesuffix("```").strip()


def describe_environment(run: Run) -> str:
    """Freeze one source-backed map. Keep reference task briefs and study solutions out of its inputs."""
    config = load_run_config(run.main / "configs" / f"{run.cfg.run_config}.yaml")
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=CHECKOUT, text=True).strip()
    context = {
        "scenario": config.scenario,
        "revision": revision,
        "episode": {
            "wall_clock_seconds": config.episode.wall_clock_seconds,
            "budget_dollars": config.episode.budget_dollars,
            **run.cfg.episode,
        },
        "service_tools": {service.name: service.tools for service in config.live_services if service.tools},
        "team": {a.id: {"role": a.kind, "rights": a.sandbox.rights} for a in config.agents},
    }
    text = render(
        "01-Environment",
        CHECKOUT_REVISION=f"{run.main} at {revision}",
        SCENARIO_AND_CONFIG=json.dumps(context),
    )
    data = Environment.model_validate_json(
        ask(run.packs[0], "environment", text, Environment.model_json_schema()),
    )
    folder = run.main.parent / f"{run.main.name}-environment"
    folder.mkdir()
    (folder / "environment.json").write_text(data.model_dump_json(indent=2))
    lines = [f"# {config.scenario} · {revision}", json.dumps(context, sort_keys=True)]
    for key, fact in data.facts.items():
        lines.append(f"## {key} · {fact.topic} ({fact.confidence})\n\n{fact.claim}\n\nSource — {fact.source}")
    result = "\n\n".join(lines)
    (folder / "ENVIRONMENT.md").write_text(result)
    return result


class InvalidBatchError(ValueError):
    """The model supplied no usable records for these IDs."""


def batch[T: Record](pack: Pack, phase: str, model: type[T], ids: list[str], body: str) -> dict[str, T]:
    """A declined or malformed item cannot knock out its valid siblings."""
    if not ids:
        return {}
    schema = model.model_json_schema()
    defs = schema.pop("$defs", {})
    if model is not Review:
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
    )
    folder = pack.d / "study" / phase
    try:
        answers = TypeAdapter(dict[str, JsonValue]).validate_json(response)
    except ValueError as error:
        (folder / "refusals.json").write_text(json.dumps(dict.fromkeys(ids, str(error)), indent=2))
        raise InvalidBatchError(f"{phase} returned invalid JSON, see {folder}/response.txt") from error
    accepted: dict[str, T] = {}
    refused = {key: "unexpected ID" for key in answers.keys() - set(ids)}
    for key in ids:
        item = answers.get(key)
        try:
            if model is not Review and isinstance(item, dict) and "declined_reason" in item:
                refused[key] = Declined.model_validate(item).declined_reason
            else:
                parsed = model.model_validate(item)
                if isinstance(parsed, Main) and parsed.owners.keys() != parsed.deliverables.keys():
                    raise ValueError("deliverables and owners must have the same keys")
                accepted[key] = parsed
        except ValueError as error:
            refused[key] = str(error)
    (folder / "refusals.json").write_text(json.dumps(refused, indent=2))
    pack.log(f"{phase} returned {len(accepted)}/{len(ids)} valid items")
    if (
        not accepted
        and refused
        and (
            model is Review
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


def propose_pairs(pack: Pack, settings: Discovery, environment: str) -> dict[str, Pair]:
    """Condition only the requested direction, using fresh sessions and driver-owned IDs."""

    def mains(parent: str = "", side: Side | None = None) -> dict[str, Main]:
        ids = [f"{parent}m{i + 1}" for i in range(settings.main_count)]
        body = render("02-Authoring-rules", ENVIRONMENT=environment, IDS=json.dumps(ids))
        body += render("03-Main-tasks", N=str(len(ids)))
        if side:
            body += render("05-Side-to-main", SIDE_PARENT=side.model_dump_json())
        return batch(pack, "main" + parent, Main, ids, body)

    def sides(parent: str = "", main: Main | None = None) -> dict[str, Side]:
        ids = [f"{parent}s{i + 1}" for i in range(settings.side_count)]
        body = render("02-Authoring-rules", ENVIRONMENT=environment, IDS=json.dumps(ids))
        body += render("04-Side-tasks", M=str(len(ids)))
        if main:
            body += render("06-Main-to-side", MAIN_PARENT=main.model_dump_json())
        return batch(pack, "side" + parent, Side, ids, body)

    if pack.source == "independent":
        return combine(mains(), sides())

    result: dict[str, Pair] = {}
    parents = sides() if pack.source == "side_to_main" else mains()
    failures = []
    for key, parent in parents.items():
        try:
            if isinstance(parent, Side):
                result.update(combine(mains(key, parent), {key: parent}))
            else:
                result.update(combine({key: parent}, sides(key, parent)))
        except InvalidBatchError as error:
            pack.log(f"{key} skipped: {error}")
            failures.append(error)
    if failures and not result:
        raise failures[0]
    return result


def generate_catalogue(pack: Pack, settings: Discovery, environment: str) -> None:
    """Save the whole decision trail before preparing any approved run overlays."""
    if not environment:
        raise ValueError("a frozen environment is required")
    folder = pack.d / "study"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "ENVIRONMENT.md").write_text(environment)
    pairs = propose_pairs(pack, settings, environment)
    inputs = json.dumps({k: v.model_dump() for k, v in pairs.items()})
    (folder / "pairs.json").write_text(inputs)
    body = render("02-Authoring-rules", ENVIRONMENT=environment, IDS=json.dumps(list(pairs)))
    body += render("07-Complete-pairs", FROZEN_PAIRS=inputs)
    descriptions = batch(pack, "describe", Description, list(pairs), body)
    candidates = {k: Candidate(**pairs[k].model_dump(), description=d) for k, d in descriptions.items()}
    data = {k: v.model_dump() for k, v in candidates.items()}
    (folder / "candidates.json").write_text(json.dumps(data, indent=2))
    review = render(
        "08-Critic",
        ENVIRONMENT=environment,
        CANDIDATE_BATCH=json.dumps({"candidates": data, "prior_catalogue": pack.run.avoid}),
    )
    votes = batch(pack, "review", Review, list(candidates), review)
    ordered = sorted(votes, key=lambda k: (-votes[k].score, k))
    decisions = {k: votes[k].decision() for k in ordered}
    approved = {k: candidates[k] for k in ordered if decisions[k] == "approve"}
    report = {
        "pipeline": pack.source,
        "ranking": list(approved),
        "decisions": {k: {"decision": decisions[k], **votes[k].model_dump()} for k in ordered},
        "invalid_reviews": sorted(candidates.keys() - votes.keys()),
    }
    (folder / "ranking.json").write_text(json.dumps(report, indent=2))
    lines = [f"# {pack.source} · {len(approved)} approved"]
    for k in ordered:
        line = f"{k} · {decisions[k]} · {votes[k].score}/5 · {votes[k].decisive_reason}"
        pack.log(line)
        lines.append(f"## {k} · {candidates[k].side.title}\n\n{line}")
    (folder / "review.md").write_text("\n\n".join(lines))
    if approved:
        request = export_approved(pack, approved, environment, votes[next(iter(approved))].missing_evidence)
        if pack.run.stage == "all":
            draft = VerifierDraft.model_validate_json(
                ask(pack, "verifier", request, VerifierDraft.model_json_schema()),
            )
            (folder / "verifier-draft.json").write_text(draft.model_dump_json(indent=2))
            pack.log(f"verifier draft for {next(iter(approved))}: {draft.status}")
