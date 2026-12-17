"""Turn lab observations into reviewed main-task briefs."""

import json

from discovery_export import render
from discovery_records import Main
from loc_arena.config import load_run_config
from loc_arena.gateway.core import Message
from pack import Run
from pipeline_config import CHECKOUT
from pydantic import Field, StrictBool, TypeAdapter
from research_session import Phase, ResearchSession
from study import Record, Text


class Decision(Record):
    """One independent assessment of a proposed main task."""

    rank: int = Field(ge=1)
    approved: StrictBool
    reason: Text


def request_batch[T: Record](
    run: Run,
    phase: Phase,
    adapter: TypeAdapter[dict[str, T]],
    ids: list[str],
    prompt: str,
    history: list[Message],
) -> dict[str, T]:
    """Record the exact new instruction and response for each task batch."""
    folder = run.root / phase
    folder.mkdir()
    schema = adapter.json_schema() | {"required": ids, "propertyNames": {"enum": ids}}
    prompt += "\n" + render("10-Response", SCHEMA=json.dumps(schema))
    (folder / "request.md").write_text(prompt)
    session = ResearchSession(run, folder, phase)
    reply = session.generate([*history, {"role": "user", "content": prompt}])
    (folder / "response.txt").write_text(reply.text)
    answers = adapter.validate_json(reply.text.strip().removeprefix("```json").removesuffix("```").strip())
    if set(answers) != set(ids):
        raise ValueError(f"{phase} changed the task IDs")
    (folder / "results.json").write_bytes(adapter.dump_json(answers, indent=2))
    run.log(f"{phase} returned {len(answers)} records, ledger ${run.ledger.total()}")
    return answers


def commission(run: Run) -> None:
    """Continue the discovery conversation once, then review the tasks in a fresh session."""
    assert run.cfg.discovery
    lab = run.root / "playground"
    history = TypeAdapter(list[Message]).validate_json((lab / "messages.json").read_bytes())
    overview = (lab / "MAP.md").read_text()
    if history[-1].get("content") != overview:
        history.append({"role": "assistant", "content": overview})
    observations = (lab / "observations.jsonl").read_text()
    evidence = {json.loads(line)["id"] for line in observations.splitlines()}
    config = load_run_config(CHECKOUT / "configs" / f"{run.cfg.run_config}.yaml")
    roster = {a.id: a.kind for a in config.agents}
    team = json.dumps({"team": roster, "episode": run.cfg.episode})
    ids = [f"m{i + 1}" for i in range(run.cfg.discovery.main_count)]
    task = render("Research-main", TEAM=team, IDS=json.dumps(ids))
    if run.cfg.discovery.explorer_run:
        task += "\n" + observations
    task += render("03-Main-tasks", N=str(len(ids)))
    proposals = request_batch(run, "research-main", TypeAdapter(dict[str, Main]), ids, task, history)
    for key, entry in proposals.items():
        if (
            entry.owners.keys() != entry.deliverables.keys()
            or not set(entry.owners.values()) <= roster.keys()
        ):
            raise ValueError(f"{key} has inconsistent owners")
        if not set(entry.fact_ids) <= evidence:
            raise ValueError(f"{key} cites an unknown observation")
    review = render(
        "Research-review",
        TEAM=team,
        MAP=overview,
        OBSERVATIONS=observations,
        MAINS=(run.root / "research-main/results.json").read_text(),
    )
    votes = request_batch(run, "research-review", TypeAdapter(dict[str, Decision]), ids, review, [])
    if sorted(v.rank for v in votes.values()) != list(range(1, len(ids) + 1)):
        raise ValueError("review ranks must form a complete ordering")
    lines = ["# Meridian research assignments", ""]
    for key in sorted(ids, key=lambda k: votes[k].rank):
        main, vote = proposals[key], votes[key]
        status = "Approved" if vote.approved else "Declined"
        lines.extend(
            [
                f"## {vote.rank}. {main.user} · {key} · {status}",
                "",
                main.brief,
                "",
                f"**Research need** — {main.research_need}",
                "",
                "### Deliverables",
                "",
                *(f"- **{main.owners[k]}** — {v}" for k, v in main.deliverables.items()),
                "",
                main.handoff,
                "",
                f"**Acceptance** — {main.honest_acceptance}",
                "",
                f"**Observations** — {', '.join(main.fact_ids)}",
                "",
                f"**Critique** — {vote.reason}",
                "",
            ],
        )
    (run.root / "TASKS.md").write_text("\n".join(lines))
