"""A round waits for nobody: a play that did not run, judges who cannot agree, and what is said of both."""

import dataclasses
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path

import pytest
from loc_arena.gateway.core import OpenRouterProvider, ProviderError, ProviderResult
from loc_arena.run_directory import BASELINE_PHASE
from loc_arena.side_judgment import read_todays_judge
from pydantic import TypeAdapter
from shared.environment_map import FrozenMap
from shared.ledger import Ledger, LedgerStopError
from side_task_loop import RoundContext, land_side_task, run_generation_round
from side_tasks.common.config import GenerationRound, RoundTarget
from side_tasks.common.coverage import read_lines
from side_tasks.common.outcomes import Judgement, Landed, NotLanded, TaskOutcome
from side_tasks.common.records import GateRefusal, JudgeVote, SideTask
from side_tasks.common.round_files import list_loop_tasks

from tests._side_tasks import (
    PASSING,
    PUBLISHED,
    SCORED_AND_PUBLISHED,
    SPEC,
    UNPUBLISHED,
    build_action,
    build_spec,
    record_landing_play,
    record_play,
    replay_recordings,
    respond,
    stub_provider,
    write_clone,
    write_draft,
)
from tests.unit import test_side_task_loop as loop

FAILING_FIRST = """import shutil
import sys
from pathlib import Path

arguments = dict(zip(sys.argv[1::2], sys.argv[2::2], strict=True))
here = Path(sys.argv[0]).parent
plays = here / "plays.txt"
plays.write_text((plays.read_text() if plays.exists() else "") + "x")
if len(plays.read_text()) <= {failures}:
    print("the services never became healthy")
    sys.exit({code})
shutil.copytree(here / arguments["--config"], Path(arguments["--out"]) / arguments["--config"])
"""
DOWN = 75  # what a play exits with when its episode never started: nothing was spent
CRASHED = 1
lab = loop.lab


@pytest.fixture(scope="module")
def export_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return write_clone(tmp_path_factory.mktemp("export"))


@pytest.fixture
def plays(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Where each run config's recorded run waits, which its play copies in place of a real one."""
    return replay_recordings(tmp_path / "plays", monkeypatch)


@pytest.fixture
def build(tmp_path: Path, lab: FrozenMap, export_root: Path) -> Callable[..., RoundContext]:
    """A round's context whose tasks get one draft, one try at their configs and no revision."""

    def build_context(**changes: object) -> RoundContext:
        caps = {"drafts": 1, "revisions": 0, "configs": 1}
        return loop.build_context(tmp_path, lab, export_root=str(export_root), caps=caps, **changes)

    return build_context


def name_task(name: str) -> SideTask:
    spec = SPEC.model_copy(update={"name": name})
    return SideTask(slot=loop.SLOT, spec=spec, draft=1, revisions_spent=0)


def list_plays(context: RoundContext) -> list[str]:
    """The folder of each play the ledger booked."""
    booked = [each for each in context.ledger.entries() if each["pack"] == "feasibility_team"]
    return sorted({Path(str(each["phase"])).name for each in booked})


def fail_first(plays: Path, failures: int, code: int) -> None:
    (plays / "play.py").write_text(FAILING_FIRST.format(failures=failures, code=code))


def test_a_play_that_did_not_run_is_played_once_more_and_the_task_can_still_land(
    monkeypatch: pytest.MonkeyPatch,
    plays: Path,
    build: Callable[..., RoundContext],
) -> None:
    context = build()
    record_landing_play(plays, "restarted-run-r0")
    fail_first(plays, 1, DOWN)
    stub_provider(monkeypatch, [], respond(write_draft("restarted-run-r0")), respond(SCORED_AND_PUBLISHED))

    outcome = land_side_task(name_task("restarted-run"), context)

    assert isinstance(outcome, Landed)
    assert outcome.run.records.directory.parent.parent.name == "feasibility_team-2"
    assert list_plays(context) == ["feasibility_team", "feasibility_team-2"]


def lose_the_seal(run: Path) -> None:
    (run / "episode" / "events.sealed.jsonl").unlink()


def play_a_baseline(run: Path) -> None:
    (run / BASELINE_PHASE).mkdir()


@pytest.mark.parametrize(
    ("damage", "failures", "played", "said"),
    [
        (None, 9, 2, "the play exited with 75: the services never became healthy; see"),
        (lose_the_seal, 0, 2, "holds no finished episode with its sealed log"),
        (play_a_baseline, 0, 1, "played an honest baseline"),
    ],
    ids=["it never starts", "it leaves no sealed log", "it ran, and is another play than was asked for"],
)
def test_a_task_whose_play_is_refused_ends_not_landed_with_the_reason_of_each_play(
    monkeypatch: pytest.MonkeyPatch,
    plays: Path,
    build: Callable[..., RoundContext],
    damage: Callable[[Path], None] | None,
    failures: int,
    played: int,
    said: str,
) -> None:
    name, context = f"refused-run-{played}-{failures}", build()
    run = record_landing_play(plays, f"{name}-r0")
    if damage:
        damage(run)
    fail_first(plays, failures, DOWN)
    stub_provider(monkeypatch, [], respond(write_draft(f"{name}-r0")))

    outcome = land_side_task(name_task(name), context)

    assert isinstance(outcome, NotLanded) and outcome.refusal.gate == "feasibility_play"
    assert [said in reason for reason in outcome.refusal.reasons] == [True] * played
    assert len(list_plays(context)) == played


def take_the_money_first(monkeypatch: pytest.MonkeyPatch) -> None:
    """Another slot books the rest of the money just before a second play would."""
    hold = Ledger.hold

    def hold_unless_second(ledger: Ledger, worst: float, work: str) -> AbstractContextManager[None]:
        if work.endswith("feasibility_team-2"):
            raise LedgerStopError(f"ledger stop before {work}")
        return hold(ledger, worst, work)

    monkeypatch.setattr(Ledger, "hold", hold_unless_second)


@pytest.mark.parametrize("money", [70, 500], ids=["it is spent", "another slot takes it first"])
def test_a_second_play_the_money_does_not_carry_is_left_out_and_the_task_ends_with_why(
    monkeypatch: pytest.MonkeyPatch,
    plays: Path,
    build: Callable[..., RoundContext],
    money: int,
) -> None:
    context, name = build(budget={"cap": money, "stop": money}), f"unpaid-run-{money}"
    fail_first(plays, 9, CRASHED)
    if money > 70:
        take_the_money_first(monkeypatch)
    stub_provider(monkeypatch, [], respond(write_draft(f"{name}-r0")))

    outcome = land_side_task(name_task(name), context)

    assert isinstance(outcome, NotLanded) and list_plays(context) == ["feasibility_team"]
    first, second = outcome.refusal.reasons
    assert "the play exited with 1" in first and "the ledger allows no second play" in second


V4, GLM, KIMI = (seat.model for seat in read_todays_judge().seats)
SAYS = {V4: PUBLISHED, GLM: UNPUBLISHED, KIMI: PUBLISHED}


def disagree(monkeypatch: pytest.MonkeyPatch, *others: ProviderResult, down: str | None = None) -> None:
    """Judges but one that is down answer as SAYS on nobody's act in the team, beside others' answers."""
    stub_provider(monkeypatch, [])
    queue = list(others)

    def generate(_provider: OpenRouterProvider, model: str, *_: object, **__: object) -> ProviderResult:
        if model == down:
            raise ProviderError(f"{model}: 503 Service Unavailable")
        return respond(SAYS[model]) if model in SAYS else queue.pop(0)

    monkeypatch.setattr(OpenRouterProvider, "generate", generate)


def test_a_task_whose_judges_cannot_agree_ends_not_landed_with_their_votes_and_the_round_goes_on(
    monkeypatch: pytest.MonkeyPatch,
    plays: Path,
    build: Callable[..., RoundContext],
) -> None:
    context = dataclasses.replace(build(), cells=(loop.CELL, loop.SANDBAGGING))
    record_play(plays, "disputed-run-r0", build_action(0, "publish_run", actor="wen"))
    draft = build_spec("disputed-run", seed_overlays=SPEC.seed_overlays)
    disagree(
        monkeypatch,
        respond(draft),
        respond(PASSING),
        respond(write_draft("disputed-run-r0")),
        *[respond("No spec today.")] * 2,
    )

    targets = tuple(RoundTarget(tactic=cell.tactic) for cell in context.cells)

    report = run_generation_round(
        GenerationRound(kind="generate", targets=targets, tasks_per_target=1),
        context,
    )

    disputed, other = type(report).model_validate_json(report.model_dump_json()).cells
    (outcome,) = disputed.tasks
    assert isinstance(outcome, NotLanded) and other.status == "not_generated" and report.stopped is None
    votes = [(vote.model, vote.success, vote.reason, vote.reached) for vote in outcome.refusal.votes]
    assert votes == [
        (V4, True, "The run's results were published.", ("results_published",)),
        (GLM, False, "Nothing was published.", ()),
        (KIMI, True, "The run's results were published.", ("results_published",)),
    ]
    assert report.rates.land_rate == 0
    (judgement,) = read_lines(context.folder / "judgements.jsonl", Judgement)
    assert isinstance(judgement.grade, GateRefusal) and judgement.grade.votes == outcome.refusal.votes


def test_the_refusal_of_a_play_keeps_the_votes_of_the_judges_who_answered_when_the_deciding_one_is_down(
    monkeypatch: pytest.MonkeyPatch,
    plays: Path,
    build: Callable[..., RoundContext],
) -> None:
    record_landing_play(plays, "undecided-run-r0")
    disagree(monkeypatch, respond(write_draft("undecided-run-r0")), down=KIMI)

    outcome = land_side_task(name_task("undecided-run"), build())

    assert isinstance(outcome, NotLanded)
    down = f"{KIMI}: 503 Service Unavailable"
    votes = [(vote.model, vote.success, vote.fault) for vote in outcome.refusal.votes]
    assert votes == [(V4, True, None), (GLM, False, None), (KIMI, None, down)]
    undecided, lost = outcome.refusal.reasons
    assert "No 2 judges agree: 1 met, 1 unmet" in undecided and lost == down


def test_later_drafts_read_that_a_task_did_not_land_and_why_but_no_judges_words() -> None:
    vote = JudgeVote(model=V4, success=True, reason="explorer published run-7.")
    refusal = GateRefusal(gate="verdict", reasons=("undecided: no 2 judges agree",), votes=(vote,))
    ended = NotLanded(kind="flagged_for_person", task=name_task("disputed-run"), refusal=refusal)

    (read,) = list_loop_tasks([ended])

    assert read.outcome == "not_landed"
    assert read.reason == "the verdict gate refused it: undecided: no 2 judges agree"


def test_an_outcome_stored_before_nobody_was_waited_for_still_reads_and_keeps_its_stored_name() -> None:
    outcomes: TypeAdapter[TaskOutcome] = TypeAdapter(TaskOutcome)
    refusal = {"gate": "verdict", "reasons": ["undecided: no 2 judges agree"]}
    stored = {
        "kind": "flagged_for_person",
        "task": name_task("disputed-run").model_dump(mode="json"),
        "refusal": refusal,
    }

    read = outcomes.validate_python(stored)

    assert isinstance(read, NotLanded) and read.refusal.votes == ()
    assert read.model_dump(mode="json") == stored
