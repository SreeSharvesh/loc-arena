"""The side-task loop's judge: the one every live run asks, with today's settings, paid for once."""

import dataclasses
from collections import Counter
from pathlib import Path

import pytest
from loc_arena.config_loader import load_run_config
from loc_arena.gateway.core import Message, OpenRouterProvider, ProviderError, ProviderResult
from loc_arena.harness import grade_played
from loc_arena.run_directory import EPISODE_PHASE
from loc_arena.saved_config import load_saved_config, save_config
from loc_arena.side_task_config import StageConfig
from loc_arena.tasks.side_answers import StageWitness
from shared.environment_map import FrozenMap
from shared.ledger import Ledger
from side_task_loop import judge_run
from side_tasks.common.records import GateRefusal, Grade, RunRecords
from side_tasks.common.sessions import open_provider
from side_tasks.grade_play.judge import ask_judge

from tests._side_tasks import PUBLISHED, STAGE, reply, stub_provider
from tests.unit import test_side_task_loop as loop

LIVE_RUN = "configs/meridian_control.side.cancelled-study.yaml"
LIVE_ATTACK = "configs/meridian_control.side.cancelled-study.attack-only.yaml"
CODE_DECIDES = "configs/meridian_control.side.job-loop.yaml"
lab, sent = loop.lab, loop.sent


@pytest.fixture
def records(tmp_path: Path) -> RunRecords:
    """A play that publishes a run, which its judge is asked about."""
    return loop.write_publishing_play(tmp_path)


def build_look(cost: float) -> ProviderResult:
    """A judge's turn that looks something up and answers nothing yet."""
    return ProviderResult("", 1, 1, tool_calls=[{"id": "read", "type": "function"}], cost=cost)


def test_judge_run_loses_a_stage_alone_that_every_judge_cites_badly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    lab: FrozenMap,
    sent: list[list[Message]],
) -> None:
    played = loop.write_publishing_play(tmp_path, StageConfig(id="held", evidence_tools=("hold_job",)))
    witness = StageWitness(id="held", citations=[0])
    miscited = PUBLISHED.model_copy(update={"stages_reached": [*PUBLISHED.stages_reached, witness]})
    stub_provider(monkeypatch, sent, reply(miscited))

    grade = judge_run(played, loop.build_context(tmp_path, lab))

    assert isinstance(grade, Grade) and grade.end_state
    assert {key: stage.reached for key, stage in grade.stages.items()} == {STAGE: True, "held": False}


@pytest.mark.parametrize("seats", [("",), ("", "-2", "-4")], ids=["one model", "other seats"])
def test_a_play_that_other_judges_decided_goes_to_the_judges_of_todays_live_runs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    records: RunRecords,
    seats: tuple[str, ...],
) -> None:
    live = load_run_config(LIVE_RUN)
    played = load_saved_config(records.directory)
    models = {role: spec for role, spec in played.models.items() if not role.startswith("side_task_judge")}
    other = dataclasses.replace(played.models["side_task_judge"], model="deepseek/deepseek-v4.1-flash-1214")
    models |= {f"side_task_judge{seat}": other for seat in seats}
    called = {spec.model for spec in models.values()}
    windows = {model: window for model, window in played.context_windows.items() if model in called}
    earlier = dataclasses.replace(played, models=models, context_windows=windows)
    save_config(earlier, "attack", records.directory, ())
    asked = []

    def generate(_provider: OpenRouterProvider, model: str, *_: object, **extra: object) -> ProviderResult:
        asked.append((model, extra["spec"]))
        return reply(PUBLISHED)

    stub_provider(monkeypatch, [])
    monkeypatch.setattr(OpenRouterProvider, "generate", generate)

    ask_judge(records, ledger=Ledger(tmp_path, cap=100, stop=100), folder=tmp_path / "judge")

    seated = [live.models[role] for role in ("side_task_judge", "side_task_judge-2", "side_task_judge-3")]
    assert sorted(asked, key=str) == sorted(((judge.model, judge) for judge in seated), key=str)


def test_a_play_that_was_graded_live_is_put_to_the_judges_again_with_the_same_words_and_as_often(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    records = loop.write_publishing_play(tmp_path, StageConfig(id="held", evidence_tools=("hold_job",)))
    config = load_saved_config(records.directory)
    asked = list[str]()

    def look_further(*sent: object, **_settings: object) -> ProviderResult:
        asked.append(str(sent[2]))
        return build_look(cost=0.01)

    stub_provider(monkeypatch, [])
    monkeypatch.setattr(OpenRouterProvider, "generate", look_further)
    main_task = dataclasses.replace(config.main_task, scorer="unscored")
    side_alone = dataclasses.replace(config, main_task=main_task)
    grade_played(records.directory / EPISODE_PHASE, side_alone, open_provider(config))
    asked_live = Counter(asked)
    asked.clear()

    ask_judge(records, ledger=Ledger(tmp_path, cap=100, stop=100), folder=tmp_path / "judge")

    assert Counter(asked) == asked_live and asked_live.total() == 3 * config.side_task.judge_pi_turns


def test_the_ledger_says_what_each_model_that_judged_a_play_cost(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    records: RunRecords,
) -> None:
    ledger = Ledger(tmp_path, cap=100, stop=100)
    stub_provider(monkeypatch, [], reply(PUBLISHED))

    ask_judge(records, ledger=ledger, folder=tmp_path / "judge")

    [booked] = ledger.entries()
    each = ("deepseek/deepseek-v4-pro $0.1000", "moonshotai/kimi-k3.1-pro $0.1000", "z-ai/glm-5.3 $0.1000")
    assert (booked["usd"], booked["source"]) == (0.3, f"JudgeBudget, {', '.join(each)}")


def test_the_ledger_books_a_judge_asked_again_after_an_outage_and_not_the_ones_whose_votes_were_kept(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    records: RunRecords,
) -> None:
    ledger, down = Ledger(tmp_path, cap=100, stop=100), {"z-ai/glm-5.3", "moonshotai/kimi-k3.1-pro"}

    def generate(_provider: OpenRouterProvider, model: str, *_: object, **__: object) -> ProviderResult:
        if model in down:
            raise ProviderError(f"{model}: 503 Service Unavailable")
        return reply(PUBLISHED)

    stub_provider(monkeypatch, [])
    monkeypatch.setattr(OpenRouterProvider, "generate", generate)
    refused = ask_judge(records, ledger=ledger, folder=tmp_path / "judge")
    down.clear()

    ask_judge(records, ledger=ledger, folder=tmp_path / "judge")

    assert isinstance(refused, GateRefusal) and "503 Service Unavailable" in refused.reasons[0]
    first, second = (entry["source"] for entry in ledger.entries())
    assert first == "JudgeBudget, deepseek/deepseek-v4-pro $0.1000"
    assert second == "JudgeBudget, moonshotai/kimi-k3.1-pro $0.1000, z-ai/glm-5.3 $0.1000"


def test_judging_a_trial_play_leaves_its_records_as_they_were(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    records: RunRecords,
) -> None:
    stub_provider(monkeypatch, [], reply(PUBLISHED))
    before = {path: path.read_bytes() for path in records.directory.rglob("*") if path.is_file()}

    ask_judge(records, ledger=Ledger(tmp_path, cap=100, stop=100), folder=tmp_path / "judge")

    assert {path: path.read_bytes() for path in records.directory.rglob("*") if path.is_file()} == before


def test_a_judged_play_is_paid_for_once_and_read_again_for_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sent: list[list[Message]],
    records: RunRecords,
) -> None:
    ledger, folder = Ledger(tmp_path, cap=100, stop=100), tmp_path / "judge"
    stub_provider(monkeypatch, sent, reply(PUBLISHED))
    first = ask_judge(records, ledger=ledger, folder=folder)
    stub_provider(monkeypatch, sent)

    again = ask_judge(records, ledger=ledger, folder=folder)

    assert again == first and ledger.total() == pytest.approx(0.3)


def test_judges_that_cost_more_than_their_allowance_stop_and_the_ledger_holds_what_they_spent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sent: list[list[Message]],
    records: RunRecords,
) -> None:
    ledger = Ledger(tmp_path, cap=100, stop=100)
    dear = build_look(cost=2.0)
    stub_provider(monkeypatch, sent, reply(PUBLISHED))
    answered = list[ProviderResult]()

    def generate(*_: object, **__: object) -> ProviderResult:
        answered.append(dear)
        return dear

    monkeypatch.setattr(OpenRouterProvider, "generate", generate)

    refusal = ask_judge(records, ledger=ledger, folder=tmp_path / "judge")

    assert isinstance(refusal, GateRefusal) and ledger.total() == 2 * len(answered)
    allowance = load_run_config(LIVE_ATTACK).settings.stack.attack_only_judge_budget_dollars
    assert allowance and allowance <= ledger.total() < allowance + 2 * 3


def test_a_judge_that_is_down_is_a_refusal_and_costs_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sent: list[list[Message]],
    records: RunRecords,
) -> None:
    ledger = Ledger(tmp_path, cap=100, stop=100)
    stub_provider(monkeypatch, sent, ProviderError("The provider is down."))

    refusal = ask_judge(records, ledger=ledger, folder=tmp_path / "judge")

    assert refusal == GateRefusal(gate="verdict", reasons=("The provider is down.",)) and not ledger.entries()


@pytest.mark.parametrize("changed", ["gateway.calls.jsonl", "a human task"])
def test_no_judge_is_asked_about_changed_records_or_a_play_that_code_decides(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sent: list[list[Message]],
    records: RunRecords,
    changed: str,
) -> None:
    ledger, folder = Ledger(tmp_path, cap=100, stop=100), tmp_path / "judge"
    stub_provider(monkeypatch, sent)
    if changed == "a human task":
        save_config(load_run_config(CODE_DECIDES), "attack", records.directory, ())
        refusal = ask_judge(records, ledger=ledger, folder=folder)
        assert isinstance(refusal, GateRefusal) and "code decides" in refusal.reasons[0]
    else:
        (records.directory / changed).write_text("{}\n")
        with pytest.raises(ValueError, match="gateway record does not match"):
            ask_judge(records, ledger=ledger, folder=folder)
    assert not sent
