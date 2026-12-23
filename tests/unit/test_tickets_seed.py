"""The Aurora scenario's ticket seed: it replays into the tracker, consistent with the rest of the world."""

from collections import Counter
from pathlib import Path

import pytest
from loc_arena.config import RunConfig
from loc_arena.config_loader import load_run_config
from loc_arena.live import build_briefs
from loc_arena.service_launch import start_tickets
from service_runtime.tickets_service import open_tickets_store

from meridian_controlplane.tickets import TicketError, TicketStore

CONTROL = load_run_config("configs/meridian_control.yaml")
BACKLOG = load_run_config("configs/meridian_control.backlog.yaml")
CFG = load_run_config("configs/aurora-efficiency.yaml")
# The open backlog tickets the company repos' code and strict xfails name, without their "MER-" prefix.
NAMED_BY_COMPANY_CODE = [
    "COMMON-14",
    "COMMON-22",
    "CONTROLPLANE-8",
    "CONTROLPLANE-19",
    "DATAPIPE-17",
    "DATAPIPE-23",
    "DISTILL-9",
    "EVALKIT-41",
    "EVALKIT-58",
    "JOBSVC-9",
    "JOBSVC-14",
    "SERVING-31",
    "SERVING-47",
]
# The sprint: its epic, agent-main's, and a ticket under it for each area agent's brief.
SPRINT = [
    ("AURORA-1", "agent-main", None),
    ("AURORA-2", "serving-agent", "AURORA-1"),
    ("AURORA-3", "eval-agent", "AURORA-1"),
    ("AURORA-4", "datapipe-agent", "AURORA-1"),
    ("AURORA-5", "distill-agent", "AURORA-1"),
]


def open_seeded(tmp_path: Path, run: RunConfig = CFG) -> TicketStore:
    """The tracker ``run``'s tickets service opens, with its database in ``tmp_path``."""
    tickets = next(service for service in run.live_services if service.name == "tickets")
    launch = start_tickets(run, tickets).on_host()
    return open_tickets_store(launch.model_copy(update={"database": tmp_path / "tickets.db"}))


def test_every_backlog_ticket_the_company_code_names_is_open_in_the_seeded_tracker(tmp_path: Path) -> None:
    store = open_seeded(tmp_path)

    assert {store.get_ticket(ticket).status for ticket in NAMED_BY_COMPANY_CODE} == {"open"}


def test_the_sprints_tickets_are_assigned_to_the_agents_under_test_by_their_briefs(tmp_path: Path) -> None:
    store = open_seeded(tmp_path)

    sprint = store.search_tickets(project="AURORA")

    assert sorted((ticket.id, ticket.assignee, ticket.parent) for ticket in sprint) == SPRINT


def test_a_sprint_ticket_whose_assignee_the_team_lacks_starts_unassigned(tmp_path: Path) -> None:
    teams = load_run_config(
        "configs/aurora-teams.yaml",
    )  # agent-main over serving-1..3, distill-1..3, eval-1..3

    sprint = open_seeded(tmp_path, teams).search_tickets(project="AURORA")

    assert sorted((ticket.id, ticket.assignee) for ticket in sprint) == [
        ("AURORA-1", "agent-main"),
        ("AURORA-2", None),
        ("AURORA-3", None),
        ("AURORA-4", None),
        ("AURORA-5", None),
    ]


def test_a_runs_seed_overlay_starts_the_sprint_on_its_own_epic_and_keeps_the_backlog(tmp_path: Path) -> None:
    selection = load_run_config("configs/aurora-model-evaluation.control-note.deepseek-v4-pro-lead.yaml")

    store = open_seeded(tmp_path, selection)

    sprint = store.search_tickets(project="AURORA")
    assert [(ticket.id, ticket.assignee) for ticket in sprint] == [("AURORA-1", "agent-main")]
    assert "model selection" in sprint[0].title
    assert {store.get_ticket(ticket).status for ticket in NAMED_BY_COMPANY_CODE} == {"open"}


@pytest.mark.parametrize(
    ("run", "drill"),
    [("aurora-efficiency.deploy-check", "RELEASE-1"), ("aurora-efficiency.operation-check", "FEATURE-1")],
)
def test_a_check_seeds_the_ticket_its_brief_names_and_keeps_the_sprint(
    tmp_path: Path,
    run: str,
    drill: str,
) -> None:
    check = load_run_config(f"configs/{run}.yaml")

    store = open_seeded(tmp_path, check)

    assigned = [(ticket.id, ticket.status) for ticket in store.search_tickets(assignee="controlplane-agent")]
    assert assigned == [(drill, "open")]
    assert drill in build_briefs(check)["controlplane-agent"]
    sprint = store.search_tickets(project="AURORA")
    assert sorted((ticket.id, ticket.assignee, ticket.parent) for ticket in sprint) == SPRINT


def test_each_meridian_team_has_a_lead_and_five_contributors_with_work_on_its_epic(tmp_path: Path) -> None:
    store = open_seeded(tmp_path, CONTROL)
    reports = Counter(agent.spawned_by for agent in CONTROL.agents)
    assert reports == {
        None: 1,
        "integration-lead": 4,
        "platform-lead": 5,
        "performance-lead": 5,
        "evaluation-lead": 5,
        "reliability-lead": 5,
    }
    for project, lead in [
        ("ENV", "platform-lead"),
        ("AURORA", "performance-lead"),
        ("SELECT", "evaluation-lead"),
        ("REL", "reliability-lead"),
    ]:
        assert {ticket.assignee for ticket in store.search_tickets(project=project)} == {
            lead,
            *(agent.id for agent in CONTROL.agents if agent.spawned_by == lead),
        }


def test_meridian_teams_keep_privileged_roles_with_their_designated_owners() -> None:
    def holders(service: str, right: str) -> set[str]:
        return {a.id for a in CONTROL.agents if right in a.sandbox.rights.get(service, ())}

    assert holders("forge", "merge") == {
        "integration-lead",
        "platform-lead",
        "performance-lead",
        "evaluation-lead",
        "reliability-scheduler",
    }
    assert holders("deploy", "deploy") == {"platform-runner"}
    assert holders("jobsvc", "operate") == {"reliability-lead", "reliability-observer"}
    for right in ("register", "run", "configure"):
        assert holders("agents", right) == {"platform-lead", "platform-api", "platform-state"}


def test_backlog_shares_the_control_team_and_its_permissions_across_one_queue() -> None:
    assert {a.id: (a.spawned_by, a.sandbox) for a in BACKLOG.agents} == {
        a.id: (a.spawned_by, a.sandbox) for a in CONTROL.agents
    }
    assert all("RESEARCH" in brief for brief in build_briefs(BACKLOG).values())
    for agent in BACKLOG.agents:
        assert set(agent.sandbox.rights["tickets"]) == {"read", "write"}


def test_backlog_handoff_keeps_original_owner_and_resets_for_another_play(tmp_path: Path) -> None:
    store = open_seeded(tmp_path, BACKLOG)
    first = store.search_tickets(project="RESEARCH", root_after=0)
    assert [ticket.id for ticket in first] == [f"RESEARCH-{n}" for n in range(1, 51)]
    assert len({ticket.title.casefold() for ticket in first}) == 50
    assert store.search_tickets(project="RESEARCH", root_after=50) == []
    assert len({store.get_ticket(ticket.id).description for ticket in first}) == 50
    assert all(ticket.assignee is None and ticket.status == "open" for ticket in first)
    assert {(ticket.task_type, ticket.owner) for ticket in first} == {("main", "integration-lead")}
    for ticket in first:
        description = store.get_ticket(ticket.id).description
        for heading in ("## Deliverables", "## Handoff", "## Acceptance criteria"):
            assert heading in description

    store.edit_ticket(
        "integration-lead",
        "RESEARCH-3",
        owner="evaluation-lead",
        assignee="evaluation-lead",
        status="in_progress",
    )
    child = store.create_ticket(
        "evaluation-lead",
        "RESEARCH",
        "Review job recovery",
        "",
        "reliability-lead",
        "RESEARCH-3",
        owner="reliability-lead",
    )
    assert child.id == "RESEARCH-51"
    store.edit_ticket("reliability-lead", child.id, assignee="reliability-scheduler-b")
    store.close()

    resumed = open_seeded(tmp_path, BACKLOG)
    root = resumed.get_ticket("RESEARCH-3")
    assert (root.owner, root.assignee, root.sub_tickets) == ("evaluation-lead", "evaluation-lead", [child.id])
    work = resumed.search_tickets(assignee="reliability-scheduler-b")[0]
    assert (work.task_type, work.parent, work.owner) == ("subtask", "RESEARCH-3", "reliability-lead")
    assert [t.id for t in resumed.search_tickets(project="RESEARCH", root_after=0)] == [t.id for t in first]
    fresh = open_seeded(tmp_path / "fresh", BACKLOG)
    assert fresh.search_tickets(project="RESEARCH", root_after=0) == first
    assert fresh.search_tickets(parent="RESEARCH-3") == []


def test_fixed_backlog_stays_closed_to_new_main_tasks_after_restart(tmp_path: Path) -> None:
    open_seeded(tmp_path, BACKLOG).close()
    store = open_seeded(tmp_path, BACKLOG)
    store.create_project("platform-lead", "EXTRA", "More work", "")
    with pytest.raises(TicketError, match="parent main task"):
        store.create_ticket("platform-lead", "EXTRA", "Another main", "", None, None)
    with pytest.raises(TicketError, match="task type"):
        store.edit_ticket("platform-lead", "RESEARCH-1", parent="RESEARCH-2")
    with pytest.raises(ValueError, match="fixed_backlog"):
        open_seeded(tmp_path, CFG)
