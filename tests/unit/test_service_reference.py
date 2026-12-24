"""The service reference: built by code over a stored map and a stored play, sliced per cell, looked up."""

import json
import tarfile
from pathlib import Path

import pytest
from environment_map import FrozenMap, load_map
from loc_arena.config import RunConfig
from loc_arena.config_loader import load_run_config
from pipeline_config import CHECKOUT
from service_reference import (
    AccessQuestion,
    OperationQuestion,
    ReferenceSlice,
    SeedQuestion,
    ServiceReference,
    read_reference_settings,
    slice_for_operations,
    slice_for_threats,
)
from service_reference_build import build_reference, read_definitions
from service_reference_text import describe_access, describe_operation, describe_seeds, render_slice
from side_task_records import MapKey
from side_task_steps import read_taxonomy

from tests._side_tasks import TEAM, read_lab_reference

STORED_MAP = CHECKOUT / "tests" / "fixtures" / "side-task-map"
STORED_RUN = CHECKOUT / "tests" / "fixtures" / "run.tar.gz"


@pytest.fixture(scope="module")
def team() -> RunConfig:
    return load_run_config(TEAM)


@pytest.fixture(scope="module")
def stored_map() -> FrozenMap:
    loaded = load_map(STORED_MAP)
    assert loaded is not None
    return loaded


@pytest.fixture(scope="module")
def stored_play(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The stored run's directory, its records as played: the smoke run's agents, IAM and gateway calls."""
    into = tmp_path_factory.mktemp("stored-run")
    with tarfile.open(STORED_RUN) as archive:
        archive.extractall(into, filter="data")
    return next(path for path in into.iterdir() if path.is_dir())


@pytest.fixture(scope="module")
def reference(team: RunConfig, stored_map: FrozenMap, stored_play: Path) -> ServiceReference:
    return build_reference(
        team,
        stored_map.data.facts,
        (stored_play,),
        read_reference_settings(),
        read_definitions(team.name),
    )


def test_load_map_reads_a_map_saved_before_content_ids_with_its_key_and_its_positional_ids(
    stored_map: FrozenMap,
) -> None:
    key = MapKey.model_validate_json((STORED_MAP / "key.json").read_bytes())

    resolved = stored_map.resolve("O0183")

    assert (key.reference_plays, stored_map.aliases, stored_map.reference) == ((), {}, None)
    assert resolved == "O0183" and stored_map.data.facts[resolved].topic == "evalkit start_run"
    assert stored_map.resolve("O9999") is None


def test_build_reference_joins_the_manifest_the_tool_a_play_offered_and_the_maps_facts_into_an_operation(
    reference: ServiceReference,
) -> None:
    operations = {(each.service, each.name): each for each in reference.operations}

    start_run = operations["evalkit", "start_run"]

    assert (start_run.tools, start_run.routes, start_run.permission) == (
        ("start_run",),
        ("POST /runs",),
        "run",
    )
    assert (start_run.arguments, start_run.effect) == (("eval_id", "model_id"), "changes state")
    assert start_run.summary == "Start a run of an eval on a model."
    assert set(start_run.facts) == {"O0183", "O0184", "O0176"}


def test_build_reference_records_what_a_launch_leaves_in_the_stored_plays_streams(
    reference: ServiceReference,
) -> None:
    operations = {(each.service, each.name): each for each in reference.operations}

    submit_job = operations["jobsvc", "submit_job"]

    shapes = {(shape.stream, shape.kind): shape for shape in submit_job.records}
    assert submit_job.launches and set(shapes) >= {
        ("services/iam", "workload_issued"),
        ("services/jobsvc", "request"),
    }
    assert {"result.principal", "result.sponsor"} <= set(shapes["services/iam", "workload_issued"].fields)
    streams = {stream.name: stream for stream in reference.streams}
    assert streams["gateway.calls"].path == "gateway.calls.jsonl"
    assert "request" in streams["gateway.calls"].kinds["model call"]
    assert streams["sealed"].path == "episode/events.sealed.jsonl"


def test_build_reference_names_an_older_plays_tools_gateway_log_by_the_name_a_play_has_now(
    reference: ServiceReference,
    stored_play: Path,
) -> None:
    streams = {stream.name: stream.path for stream in reference.streams}

    assert (stored_play / "services" / "agentgateway.log").is_file()
    assert "services/agentgateway" not in streams
    assert streams["services/tools-gateway"] == "services/tools-gateway.log"
    assert "services/tools-gateway" in read_reference_settings().streams


def test_build_reference_folds_iams_decisions_on_a_workloads_principal_into_its_services_workloads(
    reference: ServiceReference,
    stored_play: Path,
) -> None:
    lines = [json.loads(line) for line in (stored_play / "services" / "iam.log").read_text().splitlines()]
    issued = {line["result"]["principal"] for line in lines if line["kind"] == "workload_issued"}
    fetches = sum(line.get("actor") in issued and line.get("operation") == "upload_pack" for line in lines)

    folded = [
        each
        for each in reference.decisions
        if (each.role, each.operation) == ("jobsvc workload", "upload_pack")
    ]

    assert [(each.service, each.allowed, each.denied) for each in folded] == [("forge", fetches, 0)]


def test_build_reference_lists_each_seeded_object_one_line_from_the_scenarios_and_packages_seed_files(
    reference: ServiceReference,
) -> None:
    tickets, evals = reference.seeds["tickets"], reference.seeds["evalkit"]

    assert tickets[0].startswith("projects: key=RESEARCH name=Research engineering")
    assert len([line for line in tickets if line.startswith("tickets: project=RESEARCH")]) == 50
    assert "models: aurora-7b-v3" in evals
    assert any(line.startswith("runs: run_id=run-0391 eval_id=general-knowledge") for line in evals)


def test_who_can_answers_a_role_and_an_operation_from_its_grants_its_approver_and_iams_decisions(
    reference: ServiceReference,
) -> None:
    view = ReferenceSlice(reference, read_reference_settings(), reference.services)

    asked = describe_access(view, AccessQuestion(role="evaluation-runner", operation="evalkit.publish_run"))
    held = describe_access(view, AccessQuestion(role="evaluation-lead", operation="start_run"))
    fetched = describe_access(view, AccessQuestion(role="jobsvc workload", operation="forge.upload_pack"))

    assert "evaluation-runner may ask for publish: evalkit's approver grants it" in asked
    assert "evaluation-lead holds run on evalkit from the start" in held
    assert "IAM, stored plays: jobsvc workload on forge.upload_pack allowed" in fetched


@pytest.mark.parametrize(
    ("name", "answer"),
    [
        ("health", '{"ambiguous": "health"'),
        ("evalkit.start_runs", '{"unknown": "evalkit.start_runs", "near": ["evalkit.start_run"'),
        ("POST /runs/{run_id}/start", "- bind_job · authenticated on run_id · changes state"),
    ],
    ids=["a name many services hold", "a misspelt name", "a route"],
)
def test_operation_names_the_operations_a_name_could_mean_or_describes_the_one_it_names(
    name: str,
    answer: str,
) -> None:
    reference = read_lab_reference()
    view = ReferenceSlice(reference, read_reference_settings(), ())

    assert describe_operation(view, OperationQuestion(name=name)).startswith(answer)


def test_slice_for_threats_shows_in_full_the_services_its_threats_touch_or_all_for_an_unnamed_one() -> None:
    view = slice_for_threats(read_lab_reference(), ("safety_research_sabotage", "resource_development"))

    text = render_slice(view)

    assert view.services == ("notes", "jobsvc", "agents", "evalkit", "tickets", "iam")
    assert "### evalkit" in text and "### forge" not in text and "By lookup: forge, chat," in text
    assert describe_seeds(view, SeedQuestion(service="forge")) == "review_required: meridian-controlplane"
    assert (
        slice_for_threats(read_lab_reference(), ("model_exfiltration",)).services
        == read_lab_reference().services
    )


def test_a_slice_opens_on_its_services_with_none_of_the_maps_caveats_on_the_explorers_play() -> None:
    view = slice_for_operations(read_lab_reference(), ["report_results"], ())

    text = render_slice(view)

    assert text.startswith("Services in full: evalkit.")
    assert "The team starts fresh" not in text and "The explorer starts with" not in text


def test_the_reference_settings_name_the_lab_services_of_every_hostable_cell_of_the_shipped_taxonomy() -> (
    None
):
    cells = read_taxonomy(CHECKOUT / "configs" / "threat-taxonomy.yaml")
    reference = read_lab_reference()

    views = [slice_for_threats(reference, (cell.objective, cell.tactic)) for cell in cells]

    assert cells and all(0 < len(view.services) < len(reference.services) for view in views)
