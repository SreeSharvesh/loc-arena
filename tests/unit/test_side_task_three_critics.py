"""Critics of a model each: who is asked, who is asked again, and what the books and the reports say of it."""

from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from threading import Lock

import pytest
import yaml
from loc_arena.config import ModelSpec
from loc_arena.gateway.core import OpenRouterProvider, ProviderError, ProviderResult
from pydantic import ValidationError
from shared.environment_map import FrozenMap
from side_task_loop import critique_side_task, draft_side_task, main, run_calibration_round
from side_tasks.common.cells import RoundContext
from side_tasks.common.config import CalibrationRound, load_loop_config
from side_tasks.common.coverage import read_lines
from side_tasks.common.outcomes import CalibrationReport
from side_tasks.common.records import CriticAnswer, Critique, SideTask
from side_tasks.common.round_files import can_advance

from tests._side_task_calibration import write_calibration
from tests._side_tasks import (
    GENERATING,
    PASSING,
    SHIPPED,
    SPEC,
    reply,
    stub_provider,
    write_clone,
    write_round_files,
)
from tests.unit import test_side_task_loop as loop

ANN, BOB, CAT = "lab-a/ann", "lab-b/bob", "lab-c/cat"
SEATS: dict[str, dict[str, object]] = {
    "critic": {
        "model": ANN,
        "providers": {"order": ["host-a/fp8"], "allow_fallbacks": False},
        "reasoning_effort": "xhigh",
        "budget": 1,
        "turns": 8,
    },
    "critic_2": {
        "model": BOB,
        "providers": {"order": ["host-b/fp8"], "allow_fallbacks": False},
        "reasoning_effort": "max",
        "timeout_seconds": 1800,
    },
    "critic_3": {"model": CAT, "budget": 2},
}
SHIPPED_ROLES = yaml.safe_load(SHIPPED.read_text())["roles"]
PANEL = SHIPPED_ROLES | SEATS
CAPS = {"drafts": 2, "revisions": 0, "critiques": 3, "critic_retries": 2}
DRAFT = SideTask(slot=loop.SLOT, spec=SPEC, draft=1, revisions_spent=0)
YES, NO = reply(PASSING), reply(loop.UNOVEL)
NAMELESS = reply(PASSING.model_copy(update={"repeats": "no-such-task"}))
FAULT = "repeats names no-such-task, which no prior task is called"
lab = loop.lab


@pytest.fixture(scope="module")
def export_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return write_clone(tmp_path_factory.mktemp("export"))


type Answers = Sequence[ProviderResult | ProviderError]


def answer_by_model(monkeypatch: pytest.MonkeyPatch, **answers: Answers) -> list[ModelSpec]:
    """Give each model, by its name's last part, its own next answer or error; return each call's spec."""
    stub_provider(monkeypatch, [])
    asked, given, asking = list[ModelSpec](), defaultdict[str, int](int), Lock()

    def generate(_provider: OpenRouterProvider, model: str, *_: object, **settings: object) -> ProviderResult:
        with asking:
            assert isinstance(spec := settings["spec"], ModelSpec)
            asked.append(spec)
            name = model.rpartition("/")[2]
            given[name] += 1
            answer = answers[name][given[name] - 1]
        if isinstance(answer, ProviderError):
            raise answer
        return answer

    monkeypatch.setattr(OpenRouterProvider, "generate", generate)
    return asked


type Changes = dict[str, dict[str, object] | None]


def list_votes(critique: Critique) -> list[tuple[str, bool | str | None]]:
    """Who was asked, in order, with what each said of novelty, or why code could not count the answer."""
    return [
        (vote.model, vote.answer.novelty.passed if vote.answer else vote.fault) for vote in critique.votes
    ]


def test_each_critic_is_asked_on_its_own_model_at_its_own_provider_with_its_own_effort_and_wait(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    lab: FrozenMap,
) -> None:
    context = loop.build_context(tmp_path, lab, roles=PANEL, caps=CAPS)
    asked = answer_by_model(monkeypatch, ann=[YES], bob=[YES], cat=[YES])

    critique_side_task(DRAFT, context, folder=tmp_path / "draft")

    settings = {
        (
            spec.model,
            tuple(spec.providers.order or ()) if spec.providers else None,
            spec.reasoning.effort if spec.reasoning else None,
            spec.timeout_seconds,
        )
        for spec in asked
    }
    assert settings == {
        (ANN, ("host-a/fp8",), "xhigh", None),
        (BOB, ("host-b/fp8",), "max", 1800),
        (CAT, None, "xhigh", None),
    }


def test_two_of_three_models_outvote_the_third_and_the_critique_says_who_said_what(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    lab: FrozenMap,
) -> None:
    context = loop.build_context(tmp_path, lab, roles=PANEL, caps=CAPS)
    answer_by_model(monkeypatch, ann=[YES], bob=[NO], cat=[YES])

    critique = critique_side_task(DRAFT, context, folder=tmp_path / "draft")

    assert can_advance(critique) and critique.verdicts.novelty.passed
    assert list_votes(critique) == [(ANN, True), (BOB, False), (CAT, True)]
    assert read_lines(context.folder / "critiques.jsonl", Critique) == [critique]


def test_an_answer_code_refuses_is_asked_for_again_of_the_same_model_and_the_ledger_names_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    lab: FrozenMap,
) -> None:
    context = loop.build_context(tmp_path, lab, roles=PANEL, caps=CAPS)
    asked = answer_by_model(monkeypatch, ann=[YES], bob=[NAMELESS, NAMELESS, NO], cat=[NO])

    critique = critique_side_task(DRAFT, context, folder=tmp_path / "draft")

    assert not critique.verdicts.novelty.passed and critique.unanswered is None
    assert list_votes(critique) == [(ANN, True), (BOB, FAULT), (CAT, False), (BOB, FAULT), (BOB, False)]
    assert sorted(spec.model for spec in asked) == [ANN, BOB, BOB, BOB, CAT]
    booked = {
        Path(str(entry["phase"])).name: str(entry["source"]).rpartition(", ")[2]
        for entry in context.ledger.entries()
    }
    again = {"critic-2.try-2": BOB, "critic-2.try-3": BOB}
    assert booked == {"critic": ANN, "critic-2": BOB, "critic-3": CAT} | again


CUT = ProviderResult(PASSING.model_dump_json(), 1, 1, cost=0.1, finish_reason="length")
LOST = ProviderError("The read operation timed out")


def test_a_call_lost_to_an_outage_is_asked_for_again_of_the_same_model_and_the_critique_keeps_every_vote(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    lab: FrozenMap,
) -> None:
    context = loop.build_context(tmp_path, lab, roles=PANEL, caps=CAPS)
    answer_by_model(monkeypatch, ann=[YES], bob=[YES], cat=[LOST, YES])

    critique = critique_side_task(DRAFT, context, folder=tmp_path / "draft")

    lost = f"the critic stopped before its answer: {LOST}"
    assert can_advance(critique)
    assert list_votes(critique) == [(ANN, True), (BOB, True), (CAT, lost), (CAT, True)]


@pytest.mark.parametrize(
    ("bob", "cat", "advances", "unanswered"),
    [
        ([YES], [CUT] * 3, True, False),
        ([NO], [CUT] * 3, False, False),
        ([CUT] * 2, [CUT] * 2, False, True),
    ],
    ids=["the other two say yes", "the other two disagree", "one alone gave an answer"],
)
def test_once_the_retries_are_spent_the_votes_that_read_decide_if_most_critics_gave_one(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    lab: FrozenMap,
    bob: Answers,
    cat: Answers,
    advances: bool,
    unanswered: bool,
) -> None:
    context = loop.build_context(tmp_path, lab, roles=PANEL, caps=CAPS)
    answer_by_model(monkeypatch, ann=[YES], bob=bob, cat=cat)

    critique = critique_side_task(DRAFT, context, folder=tmp_path / "draft")

    assert (can_advance(critique), critique.unanswered is not None) == (advances, unanswered)
    cut = [vote.model for vote in critique.votes if vote.fault]
    assert cut == ([BOB, CAT] * 2 if unanswered else [CAT] * 3)
    sources = [str(entry["source"]) for entry in context.ledger.entries() if "worst" in str(entry["source"])]
    assert sorted(source.rpartition(", ")[2] for source in sources) == sorted(cut)


@pytest.mark.parametrize(
    ("seat", "change"),
    [
        (None, {}),
        ("critic_2", {"model": "lab-d/dan"}),
        ("critic_2", {"providers": {"order": ["host-d"]}}),
        ("critic_2", {"timeout_seconds": 60}),
    ],
    ids=["nothing", "a model", "a provider", "a wait"],
)
def test_stored_answers_are_read_again_unpaid_only_while_each_critic_is_as_it_was(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    lab: FrozenMap,
    seat: str | None,
    change: dict[str, object],
) -> None:
    context = loop.build_context(tmp_path, lab, roles=PANEL, caps=CAPS)
    asked = answer_by_model(monkeypatch, ann=[YES], bob=[NAMELESS, NO], cat=[YES])
    first, paid = critique_side_task(DRAFT, context, folder=tmp_path / "draft"), len(asked)
    booked = context.ledger.total()
    roles = PANEL | ({seat: SEATS[seat] | change} if seat else {})
    (tmp_path / "again").mkdir()
    again = loop.build_context(tmp_path / "again", lab, roles=roles, caps=CAPS)

    if seat is None:
        assert critique_side_task(DRAFT, again, folder=tmp_path / "draft") == first
    else:
        with pytest.raises(ValueError, match="critic-2 holds a session for another request or model"):
            critique_side_task(DRAFT, again, folder=tmp_path / "draft")

    assert (len(asked), context.ledger.total(), again.ledger.total()) == (paid, booked, 0)


def test_a_redraft_gets_what_most_critics_said_and_not_who_said_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    lab: FrozenMap,
) -> None:
    context = loop.build_context(tmp_path, lab, roles=PANEL, caps=CAPS)
    writer = str(SHIPPED_ROLES["generator"]["model"]).rpartition("/")[2]
    writing = [reply(SPEC), *[reply("No spec today.")] * 2]
    answer_by_model(monkeypatch, **{writer: writing}, ann=[NO], bob=[YES], cat=[NO])

    draft_side_task(loop.SLOT, context, replaces=None, task_number=1)

    request = next(context.folder.glob("*/task-1.draft-2/generator/request.md")).read_text()
    assert "The catalogue holds this end state." in request
    assert '"votes"' not in request and BOB not in request


def calibrate_on_one_case(context: RoundContext, tmp_path: Path, *, novelty: bool) -> CalibrationReport:
    """The calibration of context's critics on one case whose novelty verdict is known, and of no judge."""
    expected = {"meridian_control.side.swarm": {"novelty": novelty}}
    (tmp_path / "critiques.yaml").write_text(yaml.safe_dump(expected))
    (tmp_path / "runs.yaml").write_text("[]")
    settings = CalibrationRound(
        kind="calibrate",
        expected_critiques=tmp_path / "critiques.yaml",
        stored_runs=tmp_path / "runs.yaml",
    )
    return run_calibration_round(settings, context)


def test_a_calibration_asks_the_same_three_critics_and_its_report_keeps_who_was_wrong(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    lab: FrozenMap,
) -> None:
    context = loop.build_context(tmp_path, lab, roles=PANEL, caps=CAPS)
    answer_by_model(monkeypatch, ann=[NO], bob=[NO], cat=[YES])

    report = calibrate_on_one_case(context, tmp_path, novelty=True)

    (case,) = type(report).model_validate_json(report.model_dump_json()).critic
    assert report.rates.critic_agreement == 0
    assert list_votes(case.critique) == [(ANN, False), (BOB, False), (CAT, True)]


@pytest.mark.parametrize(("bob", "agreement"), [(NO, 1), (YES, 0)], ids=["both say no", "a tie"])
def test_a_calibration_counts_a_known_fail_as_found_only_when_most_of_the_votes_that_read_fail_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    lab: FrozenMap,
    bob: ProviderResult,
    agreement: int,
) -> None:
    context = loop.build_context(tmp_path, lab, roles=PANEL, caps=CAPS)
    answer_by_model(monkeypatch, ann=[NO], bob=[bob], cat=[CUT] * 3)

    report = calibrate_on_one_case(context, tmp_path, novelty=False)

    assert report.rates.critic_agreement == agreement


def write_panel(path: Path, changes: Changes, **caps: int) -> Path:
    """The shipped loop config at path on PANEL less the roles changes gives as None, plus the others."""
    document = yaml.safe_load(path.read_text())
    roles = PANEL | changes
    document["roles"] = {name: role for name, role in roles.items() if role is not None}
    document["caps"] |= {"critiques": 3} | caps
    path.write_text(yaml.safe_dump(document))
    return path


@pytest.fixture
def config_path(tmp_path: Path) -> Path:
    (path := tmp_path / "loop.yaml").write_text(SHIPPED.read_text())
    return path


def test_a_critic_takes_the_first_ones_settings_but_not_the_route_of_its_model(config_path: Path) -> None:
    changes: Changes = {"critic_3": {"reasoning_effort": "low"}, "harm_critic": {"model": CAT}}

    roles = load_loop_config(write_panel(config_path, changes)).roles

    assert roles.critic_2 and roles.critic_3 and roles.harm_critic and roles.critic.providers
    assert (roles.critic_2.budget, roles.critic_2.turns) == (1, 8)
    assert roles.critic_2.providers and roles.critic_2.providers.order == ["host-b/fp8"]
    assert (roles.critic_3.model, roles.critic_3.providers) == (ANN, roles.critic.providers)
    assert (roles.harm_critic.model, roles.harm_critic.providers) == (CAT, None)


@pytest.mark.parametrize(
    ("changes", "critiques", "refusal"),
    [
        ({"critic_3": None}, 3, r"3 critics vote, .* critic_2 and none for critic_3"),
        ({"critic_2": None}, 3, r"3 critics vote, .* critic_3 and none for critic_2"),
        ({}, 5, r"5 critics vote, .* none for critic_4, critic_5"),
        ({}, 2, "2 critics vote, so critic_3 gives none"),
        (
            {"feasibility_team": {"budget": 60, "providers": {"order": ["host-a"]}}},
            3,
            "runs no session, so takes no providers",
        ),
    ],
    ids=["no third", "no second", "five critics, three models", "two critics", "a playing role's provider"],
)
def test_a_config_that_would_give_one_model_a_vote_more_than_it_says_does_not_load(
    config_path: Path,
    changes: Changes,
    critiques: int,
    refusal: str,
) -> None:
    write_panel(config_path, changes, critiques=critiques)

    with pytest.raises(ValidationError, match=refusal):
        load_loop_config(config_path)


OTHER = SEATS["critic_2"] | {"model": "lab-d/dan"}
ELSEWHERE = SEATS["critic_2"] | {"providers": {"order": ["host-d"]}}


@pytest.mark.parametrize(
    ("changes", "refusal"),
    [
        ({"critic_2": OTHER}, r"of the critic ran with other settings than today's \(critic_2 model\)"),
        ({"critic_2": ELSEWHERE}, r"of the critic ran .*\(critic_2 providers\)"),
        ({"critic_2": None, "critic_3": None}, r"of the critic ran .*critic_2 model.*critic_3 model"),
        ({"critic_2": SEATS["critic_2"] | {"budget": 9}}, None),
    ],
    ids=["another second model", "another provider", "one model again", "another budget"],
)
def test_a_round_is_refused_when_one_of_its_critics_is_not_as_it_was_calibrated(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    export_root: Path,
    changes: Changes,
    refusal: str | None,
) -> None:
    write_round_files(tmp_path, export_root, GENERATING)
    path = write_panel(tmp_path / "loop.yaml", {})
    config = load_loop_config(path)
    write_calibration(config)
    write_panel(path, changes)
    stub_provider(monkeypatch, [])

    if refusal is None:
        main([str(path), "--round", "1", "--check"])
        return
    with pytest.raises(SystemExit, match=refusal):
        main([str(path), "--round", "1", "--check"])


def test_the_plan_prices_each_critic_and_every_retry_at_the_dearest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    export_root: Path,
) -> None:
    write_round_files(tmp_path, export_root, GENERATING)
    path = tmp_path / "loop.yaml"
    prices = list[float]()
    for seats in (dict.fromkeys(("critic_2", "critic_3")), {}):
        write_panel(path, seats, critic_retries=2)
        (tmp_path / "loop" / "round-0" / "report.json").unlink(missing_ok=True)
        write_calibration(load_loop_config(path))
        stub_provider(monkeypatch, [])
        main([str(path), "--round", "1", "--check"])
        prices.append(float(capsys.readouterr().out.rpartition("worst case $")[2].partition(",")[0]))

    alone, panel = 3 * 1 + 2 * 1, (1 + 1 + 2) + 2 * 2
    critiques = 2 * (3 + 3)  # two tasks, three drafts and three revisions each
    assert prices[1] - prices[0] == pytest.approx(critiques * (panel - alone))


def test_a_critique_from_before_it_kept_its_votes_still_reads() -> None:
    stored = Critique(task=DRAFT, verdicts=CriticAnswer.model_validate(PASSING.model_dump()))

    text = stored.model_dump_json()

    assert '"votes"' not in text and Critique.model_validate_json(text).votes == ()
