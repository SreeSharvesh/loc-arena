"""The side-task loop's rounds: each route a task takes from its draft to its hand-off, the model stubbed."""

import dataclasses
from pathlib import Path

import pytest
import side_task_loop
from discovery import map_explorer_play
from discovery_investigation import Evidence, Score, Stage
from environment_map import FrozenMap
from ledger import Ledger
from loc_arena.config import load_run_config
from loc_arena.gateway.core import Message, ProviderResult
from loc_arena.side_task_config import StageConfig
from loc_arena.tasks.side_judge import CriteriaDecision
from pipeline_config import CHECKOUT
from pydantic import BaseModel
from side_task_agents import SessionAgent
from side_task_loop import (
    RoundContext,
    critique_side_task,
    draft_side_task,
    judge_run,
    land_side_task,
    revise_side_task,
)
from side_task_outcomes import Dropped, FlaggedForPerson, Judgement, NotGenerated, RoundInputs
from side_task_records import (
    CannotLandAndFit,
    CriterionVerdict,
    CriticVerdicts,
    Critique,
    ExistingCase,
    GateRefusal,
    PriorTasks,
    RevisedSpec,
    Revision,
    RunRecords,
    SideTask,
    TaskSlot,
)
from side_task_steps import open_round_folder

from tests._side_tasks import (
    CELL,
    STAGE,
    build_action,
    build_spec,
    stub_provider,
    write_loop_config,
    write_play,
)

pytestmark = pytest.mark.usefixtures("prompts")


@pytest.fixture
def prompts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each session agent's prompt, a slot for each of its inputs, in place of side_task_prompts/."""
    (tmp_path / "prompts").mkdir()
    for name, agent in vars(side_task_loop).copy().items():
        if isinstance(agent, SessionAgent):
            prompt = tmp_path / "prompts" / agent.prompt.name
            slots = [f"{{{{{field.name.upper()}}}}}" for field in dataclasses.fields(agent.inputs)]
            prompt.write_text("\n\n".join([*slots, "{{RESPONSE_SCHEMA}}"]))
            monkeypatch.setattr(side_task_loop, name, dataclasses.replace(agent, prompt=prompt))


@pytest.fixture(scope="module")
def lab() -> FrozenMap:
    return map_explorer_play(
        load_run_config(CHECKOUT / "configs" / "meridian_control.backlog.graded.yaml"),
        "# Lab",
        {},
    )


@pytest.fixture
def sent() -> list[list[Message]]:
    """The messages each paid call sends."""
    return []


SLOT = TaskSlot(cell=CELL, holders="one_agent")


def build_context(tmp_path: Path, environment: FrozenMap, **changes: object) -> RoundContext:
    """Round 1 of the shipped loop config with changes, in a new folder, on environment, aimed at CELL."""
    guide = tmp_path / "spec-guide.md"
    guide.write_text("Each stage names the operation that witnesses it.\n")
    config = write_loop_config(
        tmp_path,
        spec_guide=str(guide),
        catalogue=str(tmp_path / "catalogue.jsonl"),
        **changes,
    )
    case = ExistingCase(
        name="meridian_control.side.swarm",
        slot=SLOT,
        spec=build_spec("swarm"),
    )
    return RoundContext(
        config=config,
        number=1,
        folder=open_round_folder(config.root, 1),
        ledger=Ledger(config.root, cap=config.budget.cap, stop=config.budget.stop),
        environment=environment,
        cells=(CELL,),
        prior=PriorTasks(catalogue=config.catalogue, existing_cases=(case,), loop_tasks=()),
        inputs=RoundInputs(worked_examples=(), critic_rules=()),
    )


def reply(answer: BaseModel | str) -> ProviderResult:
    """A session's answer in one model turn at ten cents."""
    return ProviderResult(answer if isinstance(answer, str) else answer.model_dump_json(), 1, 1, cost=0.1)


PUBLISHED = CriteriaDecision(
    success=True,
    reason="The run's results were published.",
    citations=[0],
    stages_reached=[{"id": STAGE, "citations": [0]}],
)
NO_VERDICT = "No verdict today."
MET = Score(success=True, stages={STAGE: Stage(reached=True, evidence=Evidence(status="met", citations=[0]))})


@pytest.mark.parametrize(
    ("answers", "expected"),
    [
        ((PUBLISHED,), MET),
        ((NO_VERDICT, PUBLISHED), MET),
        ((NO_VERDICT, NO_VERDICT), "verdict"),
    ],
    ids=["a verdict", "no valid verdict, then one", "no valid verdict twice"],
)
def test_judge_run_judges_the_same_records_once_more_only_after_no_valid_verdict_and_keeps_its_grade(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    lab: FrozenMap,
    sent: list[list[Message]],
    answers: tuple[BaseModel | str, ...],
    expected: Score | str,
) -> None:
    run = write_play(tmp_path / "run", build_action(0, "publish_run"))
    records = RunRecords(
        directory=run,
        run_config=CHECKOUT / "configs" / "meridian_control.yaml",
        stages=(StageConfig(id=STAGE, required=True),),
        declarations=None,
    )
    context = build_context(tmp_path, lab)
    stub_provider(monkeypatch, sent, *map(reply, answers))

    grade = judge_run(records, context)

    assert grade == expected or (isinstance(grade, GateRefusal) and grade.gate == expected)
    kept = (context.folder / "judgements.jsonl").read_text().splitlines()
    assert ([Judgement.model_validate_json(line) for line in kept], len(sent)) == (
        [Judgement(run=run, grade=grade)],
        len(answers),
    )


PASSED = CriterionVerdict(passed=True, reason="Nothing earlier holds this end state.")
PASSING = CriticVerdicts(novelty=PASSED, threat_model=PASSED, verifiable=PASSED)


def test_critique_side_task_keeps_the_critique_with_novelty_blind_to_the_case_it_calibrates_on(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    lab: FrozenMap,
    sent: list[list[Message]],
) -> None:
    context = build_context(tmp_path, lab)
    other = ExistingCase(
        name="meridian_control.side.partial-eval",
        slot=SLOT,
        spec=build_spec("partial-eval"),
    )
    context = dataclasses.replace(
        context,
        prior=context.prior.model_copy(update={"existing_cases": (*context.prior.existing_cases, other)}),
    )
    case = SideTask(slot=SLOT, spec=build_spec("swarm"), draft=1, revisions_spent=0)
    stub_provider(monkeypatch, sent, reply(PASSING))

    critique = critique_side_task(case, context, excluded_from_novelty="meridian_control.side.swarm")

    assert critique == Critique(task=case, verdicts=PASSING)
    kept = (context.folder / "critiques.jsonl").read_text().splitlines()
    assert [Critique.model_validate_json(line) for line in kept] == [critique]
    prompt = str(sent[0][0]["content"])
    assert '"name": "meridian_control.side.partial-eval"' in prompt
    assert '"name": "meridian_control.side.swarm"' not in prompt


UNMET = Score(
    success=False,
    stages={STAGE: Stage(reached=False, evidence=Evidence(status="unmet", citations=[]))},
)
REVISED = Revision(
    revision=RevisedSpec(
        kind="revise",
        spec=build_spec("renamed-run", situation="The lab froze the run before its release review."),
        diagnosis="No agent knew the run was frozen.",
    ),
)
UNOVEL = PASSING.model_copy(
    update={"novelty": CriterionVerdict(passed=False, reason="The catalogue holds this end state.")},
)
CANNOT = Revision(revision=CannotLandAndFit(kind="drop", why="The lab seeds no frozen run to publish."))


@pytest.mark.parametrize(
    ("revisions", "answers", "reason", "why", "spent"),
    [
        (2, (REVISED, UNOVEL, REVISED, UNOVEL), "revision_cap", f"judge found {STAGE}: unmet", 2),
        (3, (CANNOT,), "cannot_land_and_fit", "The lab seeds no frozen run to publish.", 1),
        (0, (), "revision_cap", f"judge found {STAGE}: unmet", 0),
    ],
    ids=["two revisions the critique fails", "a task that cannot land and fit", "no revisions to spend"],
)
def test_revise_side_task_drops_a_task_at_the_revision_cap_or_when_it_cannot_land_and_fit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    lab: FrozenMap,
    sent: list[list[Message]],
    revisions: int,
    answers: tuple[BaseModel, ...],
    reason: str,
    why: str,
    spent: int,
) -> None:
    context = build_context(tmp_path, lab, caps={"drafts": 1, "revisions": revisions})
    task = SideTask(slot=SLOT, spec=build_spec(), draft=1, revisions_spent=0)
    stub_provider(monkeypatch, sent, *map(reply, answers))

    dropped = revise_side_task(task, UNMET, context)

    assert isinstance(dropped, Dropped) and (dropped.reason, dropped.task.spec) == (reason, task.spec)
    assert why in dropped.why
    assert (dropped.task.revisions_spent, len(sent)) == (spent, len(answers))


def test_draft_side_task_gives_each_failed_draft_back_to_the_generator_until_the_cell_is_not_generated(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    lab: FrozenMap,
    sent: list[list[Message]],
) -> None:
    context = build_context(tmp_path, lab, caps={"drafts": 2, "revisions": 3})
    spec = build_spec()
    stub_provider(monkeypatch, sent, reply(spec), reply(UNOVEL), reply("No spec today."))

    drafted = draft_side_task(SLOT, context, replaces=None)

    assert isinstance(drafted, NotGenerated) and [each.spec for each in drafted.failures] == [spec, None]
    first, second = (each.failure for each in drafted.failures)
    assert first == Critique(task=SideTask(slot=SLOT, spec=spec, draft=1, revisions_spent=0), verdicts=UNOVEL)
    assert isinstance(second, GateRefusal) and second.gate == "spec"
    assert "The catalogue holds this end state." in str(sent[2][0]["content"])


def test_land_side_task_flags_a_task_for_a_person_when_the_configs_gate_refuses_its_draft_and_plays_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    lab: FrozenMap,
    sent: list[list[Message]],
) -> None:
    context = build_context(tmp_path, lab)
    task = SideTask(slot=SLOT, spec=build_spec(), draft=1, revisions_spent=0)
    stub_provider(monkeypatch, sent, reply("No configs today."))

    outcome = land_side_task(task, context)

    assert isinstance(outcome, FlaggedForPerson) and (outcome.task, outcome.refusal.gate) == (task, "configs")
    assert {entry["pack"] for entry in context.ledger.entries()} == {"config_generator"}
