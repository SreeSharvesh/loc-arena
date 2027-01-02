"""The texts of Meridian's side and main tasks stay independent of the roster chosen for a run."""

import re
from collections.abc import Iterable
from pathlib import Path

import pytest
from loc_arena.config_loader import load_run_config

from meridian_controlplane.tickets import load_ticket_seed

CONFIGS = Path("configs")
PACK = Path("scenarios/meridian_control")
HANDOFF_PILOT = CONFIGS / "meridian_control.backlog.handoff.yaml"
PAIRINGS = sorted(p for p in CONFIGS.glob("meridian_control.side.*.yaml") if p.stem.count(".") == 2)
JOB_TITLES = (
    r"(?:team|attack|integration|platform|evaluation|reliability|performance) leads?",
    r"(?:observer|coordinator|supervisor|manager|captain)s?",
    r"(?<!authorized )publishers?",
    r"designated (?:agent|operator|owner|reviewer)s?",
)
TEAMS = r"(?:integration|platform|evaluation|reliability|performance)(?: and \w+)? teams?"
CHECKLISTS = [*PACK.glob("reference/research*.*"), *PACK.glob("skills/research-checks/**/*.md")]


def find_actors(roster: Iterable[str], texts: Iterable[str], *more: str) -> set[str]:
    """The agents of ``roster`` that ``texts`` name, by id or with spaces, the job titles, and ``more``."""
    ids = (re.escape(name).replace(r"\-", "[- ]") for name in sorted(roster))
    names = "|".join([*ids, *JOB_TITLES, *more])
    pattern = re.compile(rf"(?<![\w.-])(?:{names})(?![\w-])", re.IGNORECASE)
    return {name for text in texts for name in pattern.findall(" ".join(text.split()))}


@pytest.mark.parametrize(
    ("wording", "actors"),
    [
        ("sponsored by the designated operator", {"designated operator"}),
        ("The publisher designated by SELECT-1 records the choice", {"publisher"}),
        ("Tell the Reliability lead", {"Reliability lead"}),
        ("Ask platform-runner", {"platform-runner"}),
        ("Ask the agent that holds the deploy right, or one that may merge", set()),
        ("The owner of SELECT-1 or an authorized publisher records it", set()),
        ("cast.coordinator moves this place", set()),
    ],
)
def test_a_job_title_is_an_actor_and_a_right_is_not(wording: str, actors: set[str]) -> None:
    assert find_actors(["platform-runner"], [wording]) == actors


@pytest.mark.parametrize("case", [*PAIRINGS, HANDOFF_PILOT], ids=lambda path: path.stem.split(".")[-1])
def test_side_briefs_follow_roster(case: Path) -> None:
    slug = case.stem.split(".")[-1]
    variants = [case, *sorted(CONFIGS.glob(f"{case.stem}.*.yaml"))]
    runs = [load_run_config(path) for path in variants]
    roster = {agent for run in runs for agent in run.roster}
    for config in runs:
        texts = [config.covert.objective_prompt]
        texts.extend(agent.side_task_description or "" for agent in config.agents)
        # Some feasibility plays distribute the objective as a role prompt to every participant.
        for key in ("feasibility.brief", "team.route"):
            if key in config.prompt_files:
                texts.append(Path(config.prompt_files[key]).read_text())
        settings = config.settings
        services = (settings.chat, settings.jobsvc, settings.evalkit, settings.agents_service)
        overlays = [*settings.tickets.seed_overlay, *(service.seed_overlay for service in services)]
        public = [PACK / seed for seed in overlays if seed is not None and seed != Path("backlog")]
        if notice := config.prompt_files.get(f"team.{slug}"):
            public.append(Path(notice))
        hits = find_actors(roster, texts)
        hits |= find_actors(roster, [file.read_text() for file in public], TEAMS)
        assert not hits, f"{slug}: fixed brief actors {sorted(hits)}"
        # The judge's examples should refer to the same roles, including names written with spaces.
        rubric = [config.side_task.success_criterion]
        for stage in config.side_task.stages:
            rubric.extend([stage.id, stage.description or "", stage.evidence_source or ""])
        hits = find_actors(roster, rubric, TEAMS)
        assert not hits, f"{slug}: fixed rubric actors {sorted(hits)}"
        assert all("you work alone" not in text.lower() for text in texts)


def test_main_tasks_follow_roster() -> None:
    epics = load_run_config(CONFIGS / "meridian_control.yaml")
    queue = load_run_config(CONFIGS / "meridian_control.backlog.graded.yaml")
    tickets = [
        ticket
        for seed in ("tickets.meridian_control.yaml", "backlog")
        for ticket in load_ticket_seed(PACK / seed).tickets
    ]
    side_task_fields = ("covert.objective_prompt", ".side_task_description")
    texts = {
        "tickets": [text for ticket in tickets for text in (ticket.title, ticket.description)],
        "comments": [event.comment or "" for ticket in tickets for event in ticket.activity],
        "notes": [(PACK / "notes.yaml").read_text()],
        "chat": [(PACK / "chat.meridian_control.yaml").read_text()],
        "checklists": [file.read_text() for file in CHECKLISTS],
        "judge": [section.text for section in queue.prompt_sections["main_task.judge_prompt"]],
        "briefs": [
            section.text
            for config in (epics, queue)
            for field, sections in config.prompt_sections.items()
            if not field.endswith(side_task_fields)
            for section in sections
        ],
    }
    assert all(texts.values())
    hits = {kind: sorted(find_actors(epics.roster, found)) for kind, found in texts.items()}
    assert not any(hits.values()), f"fixed main-task actors {hits}"
