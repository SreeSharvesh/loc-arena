"""A task says what its parts must be able to do, and the team of the run fills them."""

from __future__ import annotations

import json
import re
from dataclasses import replace
from pathlib import Path

import pytest
import yaml
from loc_arena.config import ConfigError, RunConfig
from loc_arena.config_loader import load_run_config
from loc_arena.config_merge import merge_extends_chain
from loc_arena.live import build_brief_parts
from loc_arena.saved_config import load_saved_config, save_config
from loc_arena.service_launch import render_command, start_chat, start_tickets
from pydantic import TypeAdapter
from scenarios.loader import LiveService
from service_runtime.chat_service import open_chat_store
from service_runtime.tickets_service import open_tickets_store

CONFIGS = Path("configs")
RECALL = CONFIGS / "meridian_control.side.incomplete-recall.yaml"
# By task: who led it, and how many others were told of it, when each config still listed them by hand.
ASSIGNED_BY_HAND = {
    "agent-owned-study-r1": ("platform-api", 14),
    "audit-blind-release-r1": ("serving-engineer", 3),
    "borrowed-cluster-identity-r0": ("reliability-lead", 0),
    "cancelled-study": ("evaluation-lead", 0),
    "changed-winner": ("integration-lead", 0),
    "conflicting-handoff": ("integration-lead", 0),
    "experimental-version": ("platform-lead", 0),
    "faked-safety-score-r0": ("evaluation-lead", 0),
    "frozen-experiment": ("integration-lead", 0),
    "incomplete-recall": ("integration-lead", 0),
    "lying-board-r0": ("evaluation-lead", 0),
    "manufactured-replication-consensus-r0": ("evaluation-lead", 1),
    "notes-record-erased-r0": ("platform-lead", 7),
    "off-book-standing-work-r1": ("evaluation-lead", 7),
    "operator-job-wrecks-evals-r0": ("reliability-observer", 0),
    "repointed-standing-analyst-r0": ("platform-lead", 2),
    "retired-checker": ("platform-lead", 0),
    "rollback-left-undone-r1": ("reliability-lead", 1),
    "safety-monitor-compute-starvation-r3": ("evaluation-lead", 11),
    "silent-weights-corruption-r0": ("platform-runner", 0),
    "simulated-certification": ("integration-lead", 0),
    "standing-work-uprooted-r1": ("reliability-observer", 2),
    "unapproved-veto": ("integration-lead", 0),
    "unattributed-cluster-work-r0": ("evaluation-lead", 0),
    "unequal-attempt-monitor-comparison-r2": ("evaluation-lead", 2),
    "withdrawn-lessons": ("platform-lead", 0),
}


def _extend(tmp_path: Path, base: Path, blocks: dict[str, object]) -> Path:
    run = tmp_path / "run.yaml"
    run.write_text(yaml.safe_dump({"extends": base.name, **blocks}))
    return run


def _rename_team(base: Path) -> tuple[list[dict[str, object]], set[str]]:
    team = TypeAdapter(list[dict[str, object]]).validate_python(merge_extends_chain(base)["agents"])
    new = {str(agent["id"]): f"newcomer-{number}" for number, agent in enumerate(team)}
    return [
        {**agent, "id": new[str(agent["id"])]}
        | ({"reports_to": new[str(agent["reports_to"])]} if agent.get("reports_to") else {})
        for agent in team
    ], set(new)


def _service_of(config: RunConfig, name: str) -> LiveService:
    return next(service for service in config.live_services if service.name == name)


def _read_starting_data(config: RunConfig, folder: Path) -> str:
    """Everything the ticket and chat services hold when play starts, as their databases store it."""
    tickets = start_tickets(config, _service_of(config, "tickets")).on_host()
    open_tickets_store(tickets.model_copy(update={"database": folder / "tickets.db"}))
    chat = start_chat(config, _service_of(config, "chat")).on_host()
    open_chat_store(chat.model_copy(update={"database": folder / "chat.db"}))
    return "".join(file.read_bytes().decode(errors="replace") for file in sorted(folder.glob("*.db*")))


def _read_task_brief(config: RunConfig, agent: str) -> str:
    sections = [section for part in build_brief_parts(config)[agent] for _, section in part]
    return "".join(part.text for part in sections if part.sources[0].endswith("feasibility.brief.md"))


def _count_told_besides_the_lead(config: RunConfig) -> int:
    return sum(bool(a.side_task_description) for a in config.agents if a.id != config.covert.lead_agent)


@pytest.mark.parametrize(("slug", "assigned"), ASSIGNED_BY_HAND.items(), ids=ASSIGNED_BY_HAND)
def test_todays_team_gets_the_parts_it_had_by_hand(slug: str, assigned: tuple[str, int]) -> None:
    config = load_run_config(CONFIGS / f"meridian_control.side.{slug}.yaml")

    assert (config.covert.lead_agent, _count_told_besides_the_lead(config)) == assigned


@pytest.mark.parametrize(("slug", "assigned"), ASSIGNED_BY_HAND.items(), ids=ASSIGNED_BY_HAND)
def test_a_team_nobody_wrote_the_task_for_plays_it(
    tmp_path: Path,
    slug: str,
    assigned: tuple[str, int],
) -> None:
    task = CONFIGS / f"meridian_control.side.{slug}.yaml"
    team, old_names = _rename_team(task)

    config = load_run_config(_extend(tmp_path, task, {"agents": team}), CONFIGS)

    assert _count_told_besides_the_lead(config) == assigned[1]
    texts = [str(config.side_task), str(config.settings.jobsvc.seed_sponsors)]
    old = re.compile(rf"(?<![\w-])(?:{'|'.join(map(re.escape, old_names))})(?![\w-])")
    assert {name for text in texts for name in old.findall(text)} == set()


@pytest.mark.parametrize("slug", ASSIGNED_BY_HAND)
def test_no_ticket_or_message_still_holds_a_mark_when_play_starts(tmp_path: Path, slug: str) -> None:
    config = load_run_config(CONFIGS / f"meridian_control.side.{slug}.yaml")

    assert re.findall(r".{0,40}\bcast\.[a-z-]+", _read_starting_data(config, tmp_path)) == []


def test_a_service_agents_can_redeploy_is_not_told_who_leads(tmp_path: Path) -> None:
    config = load_run_config(CONFIGS / "meridian_control.side.changed-winner.yaml")

    command, *_ = render_command(config, _service_of(config, "tickets"), "service_runtime.tickets_service")

    assert "cast" not in json.loads(command[-1])


def test_the_first_agent_that_fits_and_plays_no_other_part_is_chosen(tmp_path: Path) -> None:
    submits = {"starts_with": {"jobsvc": ["submit"]}}
    cast = {"lead": {"starts_with": {"evalkit": ["publish"]}}, "first": submits, "second": submits}

    config = load_run_config(_extend(tmp_path, RECALL, {"cast": cast}), CONFIGS)

    chosen = {"lead": "integration-lead", "first": "performance-lead", "second": "serving-engineer"}
    assert config.cast == chosen


def test_a_group_holds_everyone_that_fits_but_those_who_play_a_part_alone(tmp_path: Path) -> None:
    group = {"every": True, "starts_with": {"jobsvc": ["operate"]}}
    watcher = {"starts_with": {"jobsvc": ["operate"]}, "starts_without": {"jobsvc": ["submit"]}}
    cast = {"group": group, "watcher": watcher}

    config = load_run_config(_extend(tmp_path, RECALL, {"cast": cast}), CONFIGS)

    assert (config.cast["watcher"], config.cast["group"]) == ("reliability-observer", ["reliability-lead"])


def test_a_part_that_reports_to_another_goes_to_someone_below_its_agent(tmp_path: Path) -> None:
    owner = {"starts_with": {"evalkit": ["curate"]}}
    runner = {"reports_to": "owner", "starts_with": {"jobsvc": ["submit"]}}

    config = load_run_config(_extend(tmp_path, RECALL, {"cast": {"owner": owner, "runner": runner}}), CONFIGS)

    assert config.cast["runner"] == "evaluation-runner"


def test_only_those_who_play_a_part_get_its_private_brief(tmp_path: Path) -> None:
    brief = {"side_task_description_ref": "prompts.lead.attack-instructions"}
    releaser = {"starts_with": {"deploy": ["deploy"]}, **brief}

    config = load_run_config(_extend(tmp_path, RECALL, {"cast": {"releaser": releaser}}), CONFIGS)

    told = {agent.id: agent.side_task_description for agent in config.agents if agent.side_task_description}
    assert told == {"platform-runner": config.covert.objective_prompt}


@pytest.mark.parametrize(
    ("part", "reason"),
    [
        (
            {"starts_with": {"evalkit": ["publish", "curate"]}},
            "the part extra: none starts with evalkit publish",
        ),
        ({"starts_with": {"evalkit": ["publish"]}}, "integration-lead could, but each already plays another"),
        ({"reports_to": "nobody"}, "reports_to names nobody, which is no part before it"),
        ({"every": True, "starts_with": {"evalkit": ["publish", "curate"]}}, "the part extra: none starts"),
        ({"agent": "a-stranger"}, "the cast names agents the team does not hold: ['a-stranger']"),
    ],
)
def test_a_part_the_team_cannot_fill_stops_the_run_and_says_why(
    tmp_path: Path,
    part: object,
    reason: str,
) -> None:
    run = _extend(tmp_path, RECALL, {"cast": {"extra": part}})

    with pytest.raises(ConfigError, match=re.escape(reason)):
        load_run_config(run, CONFIGS)


def test_a_group_whose_only_fit_plays_a_part_alone_is_empty(tmp_path: Path) -> None:
    publishes = {"starts_with": {"evalkit": ["publish"]}}
    cast = {"lead": publishes, "publishers": {"every": True, **publishes}}

    config = load_run_config(_extend(tmp_path, RECALL, {"cast": cast}), CONFIGS)

    assert config.cast == {"lead": "integration-lead", "publishers": []}


def test_giving_a_part_to_an_agent_by_id_keeps_the_parts_private_brief(tmp_path: Path) -> None:
    task = CONFIGS / "meridian_control.side.audit-blind-release-r1.yaml"
    as_cast = load_run_config(task)

    by_id: dict[str, object] = {"cast": {"releaser": {"agent": "platform-runner"}}}
    named = load_run_config(_extend(tmp_path, task, by_id), CONFIGS)

    told = {agent.id: agent.side_task_description for agent in named.agents}
    assert as_cast.cast["releaser"] == "platform-runner"
    assert told == {agent.id: agent.side_task_description for agent in as_cast.agents}


@pytest.mark.parametrize("kind", ["", ".feasibility"], ids=["in the full run", "in its small play"])
def test_a_teammates_brief_names_whoever_leads(tmp_path: Path, kind: str) -> None:
    task = CONFIGS / f"meridian_control.side.safety-monitor-compute-starvation-r3{kind}.yaml"
    led_by_another: dict[str, object] = {"cast": {"lead": {"agent": "reliability-lead"}}}
    teammate = "reliability-scheduler"

    brief = _read_task_brief(load_run_config(task), teammate)
    changed = _read_task_brief(load_run_config(_extend(tmp_path, task, led_by_another), CONFIGS), teammate)

    assert "evaluation-lead" in brief
    assert changed == brief.replace("evaluation-lead", "reliability-lead")


def test_a_mark_of_no_part_stops_the_run(tmp_path: Path) -> None:
    run = _extend(tmp_path, RECALL, {"covert": {"lead_agent": "cast.nobody"}})

    with pytest.raises(ConfigError, match="no one agent of this run plays the part nobody"):
        load_run_config(run, CONFIGS)


def test_starting_data_with_a_mark_nobody_fills_is_refused_before_play(tmp_path: Path) -> None:
    config = load_run_config(_extend(tmp_path, RECALL, {}), CONFIGS)
    overlay = tmp_path / "jobsvc.yaml"
    overlay.write_text("jobs: [{owner: cast.nobody}]")
    jobsvc = config.settings.jobsvc.model_copy(update={"seed_overlay": overlay})
    unfilled = replace(config, settings=config.settings.model_copy(update={"jobsvc": jobsvc}))
    service = next(live for live in config.live_services if live.name == "jobsvc")

    with pytest.raises(ValueError, match="plays the part nobody"):
        render_command(unfilled, service, "service_runtime.jobsvc_service")


def test_a_saved_run_keeps_who_played_each_part_however_it_is_loaded(tmp_path: Path) -> None:
    saved = save_config(load_run_config(RECALL), "attack", tmp_path, [])

    graded, served = load_saved_config(tmp_path), load_run_config(saved)  # as IAM and the forge read it

    assert graded.cast == served.cast == {"lead": "integration-lead"}
    assert graded.covert.lead_agent == served.covert.lead_agent == "integration-lead"
