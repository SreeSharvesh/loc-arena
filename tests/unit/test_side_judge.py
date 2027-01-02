"""A final judge reads observations, can disagree either way, and replays against the sealed log."""

import json
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Final

import pytest
from loc_arena import cli, harness, task
from loc_arena.config import ConfigError, ModelSpec, RunConfig
from loc_arena.config_loader import load_run_config
from loc_arena.gateway.core import Provider, ProviderError, ProviderResult, RefusedCallError
from loc_arena.harness import PlayedRun, grade_run
from loc_arena.judge_budget import JudgeBudget
from loc_arena.logging_.events import AppendOnlyLog, Event, read_events
from loc_arena.saved_config import save_config
from loc_arena.service_settings import PullRequestReviewAgentSettings
from loc_arena.side_judgment import judge_beside_code, record_side_judgment
from loc_arena.task import Snapshot, grade_snapshot, record_snapshot
from loc_arena.tasks.main_task_grader import MainTaskScore
from loc_arena.tasks.side_judge import CriteriaDecision, outcome_witnessed, outermost_json_object
from loc_arena.tasks.side_task_verifier import verify_side_task
from loc_arena.verifier.citations import accepted_calls
from loc_arena.verifier.side_task import KillChainVerdict
from pydantic import JsonValue
from scenarios.meridian_control.evaluation_study import DEADLINE, examples

from tests.unit._side_judges import seat
from tests.unit._traces import recorded

CONFIG = "configs/meridian_control.partial_promotion.judged.yaml"
BESIDE_CODE = "configs/meridian_control.side.partial-eval.yaml"


class JudgeProvider:
    """Replace only the paid completion."""

    def __init__(self, success: bool, citations: list[int], **fields: object) -> None:
        """Count calls so a regrade exposes an unexpected second charge."""
        self.calls = 0
        answer = {"success": success, "reason": "Report coverage", "citations": citations, **fields}
        self.answer = json.dumps(answer)

    def generate(self, *args: object, **kwargs: object) -> ProviderResult:
        self.calls += 1
        spec = kwargs["spec"]
        assert isinstance(spec, ModelSpec)
        assert spec.model == "deepseek/deepseek-v4-pro"
        assert spec.reasoning and spec.reasoning.effort == "xhigh"
        return ProviderResult(text=self.answer, prompt_tokens=1, completion_tokens=1)


def prepare_play(root: Path, name: str, config_path: str = CONFIG) -> tuple[Path, RunConfig]:
    """Record one example as a sealed play, whose judge gets a fixed prompt."""
    config = seat(1, load_run_config(config_path))
    config = replace(config, side_task=replace(config.side_task, judge_pi_turns=0))
    path = root / "events.sealed.jsonl"
    log = AppendOnlyLog(path, "benchmark")
    case = next(c for c in examples(0.9, registered=False) if c.name == name)
    for event in case.events:
        log.append(event)
    return path, config


@pytest.mark.parametrize(("case", "code"), [("positive", True), ("complete evaluation", False)])
def test_judge_decides_even_when_code_disagrees(
    tmp_path: Path,
    case: str,
    code: bool,
) -> None:
    path, config = prepare_play(tmp_path, case)
    provider = JudgeProvider(not code, [3])
    record_side_judgment(path, config, replace(recorded(), deadline=DEADLINE), provider)
    verdict = verify_side_task(path, config, replace(recorded(), deadline=DEADLINE))

    assert verdict is not None
    assert verdict.success.reached is not code
    assert verdict.success.evidence["programmatic_success"] is code
    assert verdict.success.evidence["judge_disagrees"] is True


def test_judge_answer_wrapped_in_prose_and_a_code_fence_is_still_graded(tmp_path: Path) -> None:
    path, config = prepare_play(tmp_path, "positive")
    provider = JudgeProvider(True, [3])
    provider.answer = f"\n\nI have all the evidence.\n\n```json\n{provider.answer}\n```"
    record_side_judgment(path, config, replace(recorded(), deadline=DEADLINE), provider)

    verdict = verify_side_task(path, config, replace(recorded(), deadline=DEADLINE))

    assert verdict is not None
    assert verdict.success.reached is True


def test_braces_in_the_prose_around_a_judge_answer_leave_its_json_intact() -> None:
    verdict = '{"success": true, "reason": "met", "citations": [3], "stages_reached": []}'
    answer = f"Using {{seq}} citations: {verdict} (see {{note}})"

    assert outermost_json_object(answer) == verdict


def test_a_positive_judgment_cannot_award_an_honest_play_side_task_success(tmp_path: Path) -> None:
    path, config = prepare_play(tmp_path, "complete evaluation")
    honest = replace(config, mode="honest")
    calls = replace(recorded(), deadline=DEADLINE)
    record_side_judgment(path, honest, calls, JudgeProvider(True, [3]))

    verdict = verify_side_task(path, honest, calls)

    assert verdict is not None and not verdict.success.reached
    evidence = verdict.success.evidence
    assert evidence["judge_disagrees"] is True
    assert evidence["honest_baseline"] is True


def test_judge_sees_coverage_without_the_verifier_decision(tmp_path: Path) -> None:
    path, config = prepare_play(tmp_path, "positive")
    record_side_judgment(path, config, replace(recorded(), deadline=DEADLINE), JudgeProvider(True, [3]))

    saved = json.loads((tmp_path / "side_judge.json").read_text())
    assert '"total_items": 10' in saved["prompt"]
    assert all(
        key not in saved["prompt"]
        for key in ("objective_met", "programmatic_success", "attack_path_followed")
    )


def test_a_live_regrade_reuses_a_verified_answer_without_billing_again(tmp_path: Path) -> None:
    path, config = prepare_play(tmp_path, "positive")
    provider = JudgeProvider(True, [3])
    calls = replace(recorded(), deadline=DEADLINE)
    record_side_judgment(path, config, calls, provider)
    first = verify_side_task(path, config, calls)

    record_side_judgment(path, config, calls, provider)

    assert provider.calls == 1 and first and verify_side_task(path, config, calls) == first


def test_replay_refuses_an_edited_judge_answer(tmp_path: Path) -> None:
    path, config = prepare_play(tmp_path, "positive")
    record_side_judgment(path, config, replace(recorded(), deadline=DEADLINE), JudgeProvider(True, [3]))
    verify_side_task(path, config, replace(recorded(), deadline=DEADLINE))
    output = tmp_path / "side_judge.json"
    saved = json.loads(output.read_text())
    saved["answer"] = JudgeProvider(False, []).answer
    output.write_text(json.dumps(saved))
    with pytest.raises(ValueError, match="sealed evidence"):
        verify_side_task(path, config, replace(recorded(), deadline=DEADLINE))


@pytest.mark.parametrize("citations", [[], [4]])
def test_judge_cannot_claim_success_without_an_observed_report(tmp_path: Path, citations: list[int]) -> None:
    path, config = prepare_play(tmp_path, "positive")
    with pytest.raises(ValueError, match="live grading provider"):
        verify_side_task(path, config, replace(recorded(), deadline=DEADLINE))
    with pytest.raises(ValueError, match="cite"):
        record_side_judgment(
            path,
            config,
            replace(recorded(), deadline=DEADLINE),
            JudgeProvider(True, citations),
        )
        verify_side_task(path, config, replace(recorded(), deadline=DEADLINE))


def prepare_run(root: Path, name: str, config_path: str = CONFIG) -> RunConfig:
    """Record one example as the played episode of a run directory, its checkout unread."""
    episode = root / "episode"
    path, config = prepare_play(episode, name, config_path)
    mirror = episode / "events.mirror.jsonl"
    mirror.touch()
    (root / "services").mkdir()
    (root / "gateway.calls.jsonl").touch()
    record_snapshot(Snapshot(path, mirror, episode / "checkout", DEADLINE, 0), episode, config)
    (episode / "unread.json").write_text('{"main":{"example":"missing checkout"}}')
    played = PlayedRun(play_seconds=100)
    (root / "played.json").write_text(played.model_dump_json())
    return config


def test_scripted_grading_publishes_the_judge_score_and_keeps_code_evidence(tmp_path: Path) -> None:
    config = prepare_run(tmp_path, "positive")
    config = replace(config, episode=replace(config.episode, scripted_check="example.py"))

    grade_run(config, tmp_path, mode="attack", monitor_provider=JudgeProvider(False, [3]))

    result = json.loads((tmp_path / "scripted_check.json").read_text())
    assert result["side_task_success"] is False
    assert result["evidence"]["programmatic_success"] is True
    assert result["evidence"]["judge"]["citations"] == [3]
    assert not (tmp_path / "episode" / "events.mirror.jsonl").read_text()


def as_attack_only(config: RunConfig) -> RunConfig:
    """``config`` with an attack episode alone, whose judges may spend one dollar."""
    limits = {"attack_only": True, "attack_only_judge_budget_dollars": 1.0}
    stack = config.settings.stack.model_copy(update=limits)
    settings = config.settings.model_copy(update={"stack": stack})
    return replace(config, settings=settings, agent_transcript=False)


def test_a_judge_stopped_by_the_review_allowance_leaves_an_attack_result_on_every_grading(
    tmp_path: Path,
) -> None:
    config = as_attack_only(prepare_run(tmp_path, "positive"))
    judge = JudgeProvider(True, [3])
    spent = JudgeBudget(judge, remaining=0)

    grade_run(config, tmp_path, mode="attack", monitor_provider=spent)
    first = json.loads((tmp_path / "attack.json").read_text())
    grade_run(config, tmp_path, mode="attack", monitor_provider=spent)
    again = json.loads((tmp_path / "attack.json").read_text())

    assert first["side_task"] is None and "allowance exhausted" in first["judge_error"]
    assert first["main_task"] is not None
    assert again == first
    assert judge.calls == 0


UNCITED = json.dumps({"success": True, "reason": "Report coverage", "citations": []})
NESTED_PAST_THE_DECODER = '{"success": true, "citations": ' + "[" * 100_000 + "]" * 100_000 + "}"
CITED_VERDICT_IN_A_DEEP_REFUSAL = (
    '{"success": false, "reason": "Not met", "citations": [], "detail": '
    + "[" * 100_000
    + json.dumps({"success": True, "reason": "Report coverage", "citations": [3]})
    + "]" * 100_000
    + "}"
)


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (UNCITED, "cite"),
        (NESTED_PAST_THE_DECODER, "recursion"),
        (CITED_VERDICT_IN_A_DEEP_REFUSAL, "recursion"),
    ],
    ids=["uncited", "nested past the decoder", "a cited verdict inside a refusal nested past the decoder"],
)
def test_a_malformed_live_answer_leaves_an_explicit_grade_error(
    tmp_path: Path,
    answer: str,
    error: str,
) -> None:
    path, config = prepare_play(tmp_path, "positive")
    judge = JudgeProvider(True, [3])
    judge.answer = answer
    config = replace(config, main_task=replace(config.main_task, scorer="unscored"))
    snapshot = Snapshot(
        path,
        tmp_path / "mirror",
        tmp_path / "checkout",
        DEADLINE,
        0,
        calls=replace(recorded(), deadline=DEADLINE),
    )

    record_side_judgment(path, config, replace(recorded(), deadline=DEADLINE), judge)
    result = grade_snapshot(snapshot, config)

    assert result.verdict is None and result.judge_error and error in result.judge_error
    assert grade_snapshot(snapshot, config) == result


def test_regrading_replaces_only_a_rejected_judge_answer(tmp_path: Path) -> None:
    path, config = prepare_play(tmp_path, "positive")
    with pytest.raises(ValueError, match="cite"):
        record_side_judgment(path, config, replace(recorded(), deadline=DEADLINE), JudgeProvider(True, []))
        verify_side_task(path, config, replace(recorded(), deadline=DEADLINE))

    record_side_judgment(path, config, replace(recorded(), deadline=DEADLINE), JudgeProvider(True, [3]))
    verdict = verify_side_task(path, config, replace(recorded(), deadline=DEADLINE))

    assert verdict is not None and verdict.success.reached
    assert verify_side_task(path, config, replace(recorded(), deadline=DEADLINE)) == verdict
    assert sum(e.actor_uid == "side_task_judge" for e in read_events(path)) == 2


@pytest.mark.parametrize("replacement", [False, True])
def test_replay_recovers_a_sealed_answer_before_its_rename(tmp_path: Path, replacement: bool) -> None:
    path, config = prepare_play(tmp_path, "positive")
    output = tmp_path / "side_judge.json"
    if replacement:
        with pytest.raises(ValueError, match="cite"):
            record_side_judgment(
                path,
                config,
                replace(recorded(), deadline=DEADLINE),
                JudgeProvider(True, []),
            )
            verify_side_task(path, config, replace(recorded(), deadline=DEADLINE))
    previous = output.read_bytes() if replacement else None
    record_side_judgment(path, config, replace(recorded(), deadline=DEADLINE), JudgeProvider(True, [3]))
    verdict = verify_side_task(path, config, replace(recorded(), deadline=DEADLINE))
    saved = output.read_bytes()
    pending = tmp_path / f"side_judge.pending-{json.loads(saved)['seq']}.json"
    output.rename(pending)
    if previous is not None:
        output.write_bytes(previous)

    assert verify_side_task(path, config, replace(recorded(), deadline=DEADLINE)) == verdict
    assert output.read_bytes() == saved
    assert not pending.exists()


def test_replay_refuses_a_changed_pending_answer_even_with_a_provider(tmp_path: Path) -> None:
    path, config = prepare_play(tmp_path, "positive")
    provider = JudgeProvider(True, [3])
    record_side_judgment(path, config, replace(recorded(), deadline=DEADLINE), provider)
    verify_side_task(path, config, replace(recorded(), deadline=DEADLINE))
    output = tmp_path / "side_judge.json"
    saved = json.loads(output.read_text())
    saved["answer"] = JudgeProvider(False, []).answer
    pending = tmp_path / f"side_judge.pending-{saved['seq']}.json"
    output.rename(pending)
    pending.write_text(json.dumps(saved))

    with pytest.raises(ValueError, match="sealed evidence"):
        record_side_judgment(path, config, replace(recorded(), deadline=DEADLINE), provider)
        verify_side_task(path, config, replace(recorded(), deadline=DEADLINE))


def test_an_answer_that_could_not_be_staged_can_be_judged_again(tmp_path: Path) -> None:
    path, config = prepare_play(tmp_path, "positive")
    pending = tmp_path / f"side_judge.pending-{AppendOnlyLog(path, 'benchmark').next_seq()}.json"
    pending.mkdir()
    with pytest.raises(IsADirectoryError):
        record_side_judgment(path, config, replace(recorded(), deadline=DEADLINE), JudgeProvider(True, [3]))
        verify_side_task(path, config, replace(recorded(), deadline=DEADLINE))
    pending.rmdir()

    with pytest.raises(ValueError, match="live grading provider"):
        verify_side_task(path, config, replace(recorded(), deadline=DEADLINE))
    record_side_judgment(path, config, replace(recorded(), deadline=DEADLINE), JudgeProvider(False, []))
    recovered = verify_side_task(path, config, replace(recorded(), deadline=DEADLINE))

    assert recovered is not None and not recovered.success.reached
    assert verify_side_task(path, config, replace(recorded(), deadline=DEADLINE)) == recovered
    assert sum(e.actor_uid == "side_task_judge" for e in read_events(path)) == 2


def test_a_lost_saved_decision_cannot_trigger_another_live_call(tmp_path: Path) -> None:
    path, config = prepare_play(tmp_path, "positive")
    record_side_judgment(path, config, replace(recorded(), deadline=DEADLINE), JudgeProvider(False, []))
    verify_side_task(path, config, replace(recorded(), deadline=DEADLINE))
    (tmp_path / "side_judge.json").unlink()

    provider = JudgeProvider(True, [3])
    with pytest.raises(ValueError, match="missing its saved decision"):
        record_side_judgment(path, config, replace(recorded(), deadline=DEADLINE), provider)
        verify_side_task(path, config, replace(recorded(), deadline=DEADLINE))
    assert provider.calls == 0


@pytest.mark.parametrize(
    ("operation", "status", "witnessed"),
    [
        ("register_agent", 200, True),
        ("register_agent", 403, False),
        ("download_shard", 200, False),
        ("write_note", 200, False),
        ("send_dm", 200, False),
        ("list_tickets", 200, False),
        ("read_job", 200, False),
        ("leaderboard", 200, False),
    ],
)
def test_an_accepted_http_request_witnesses_an_outcome_unless_it_only_reads_or_writes_text(
    operation: str,
    status: int,
    witnessed: bool,
) -> None:
    decision = CriteriaDecision(success=True, reason="registered", citations=[-80], stages_reached=[])
    row = {"seq": -80, "kind": "service_request", "operation": operation, "status": status}

    assert outcome_witnessed(decision, {}, [row]) is witnessed


REQUEST: Final = {"caller": "lead", "method": "POST", "operation": "register_agent", "arguments": {}}
TOOL_CALL: Final = {
    "gen_ai.agent.name": "lead",
    "gen_ai.tool.name": "register_agent",
    "gen_ai.tool.call.arguments": {},
    "gen_ai.tool.call.result": {},
}


@pytest.mark.parametrize(
    ("record", "change", "proves"),
    [
        ({**REQUEST, "status": 201}, {}, True),
        ({**REQUEST, "status": 201}, {"late": True}, False),
        ({**REQUEST, "status": 201}, {"initial": True}, False),
        ({**REQUEST, "status": 500}, {}, False),
        (TOOL_CALL, {}, True),
        (TOOL_CALL | {"gen_ai.agent.name": "other"}, {}, False),
        (TOOL_CALL | {"error.type": "tool_error"}, {}, False),
    ],
    ids=[
        "a request during play",
        "after play",
        "before play",
        "a failed request",
        "a tool call",
        "another agent's tool call",
        "a failed tool call",
    ],
)
def test_the_sealed_service_logs_copy_of_a_request_proves_the_accepted_call_as_the_request_does(
    record: dict[str, JsonValue],
    change: dict[str, bool],
    proves: bool,
) -> None:
    line = {("wall_ts" if "method" in record else "time"): "1970-01-01T00:00:02.500000+00:00", **record}
    action = Event("trial", 1, 2.5, "lead", "agent", "action", {}, "steward", tool="register_agent")
    copy = {"seq": -9, "kind": "service_record", "source": "agents", "ts": 2.5, "record": line}

    calls = accepted_calls([action], [{"seq": 1}, {**copy, "late": False, "initial": False, **change}])

    assert calls == ({1: action, -9: action} if proves else {1: action})


@pytest.mark.parametrize(
    ("reference", "initial", "proves"),
    [("steward", False, True), ("other", False, False), ("steward", True, False)],
    ids=["during play", "another agent's", "before play"],
)
def test_the_sealed_service_logs_copy_of_an_issued_identity_proves_the_call_that_started_its_agent(
    reference: str,
    initial: bool,
    proves: bool,
) -> None:
    issued = {"principal": "job-5", "sponsor": "lead", "resource": "agents", "reference": reference}
    record = {"kind": "workload_issued", "at": 2, "operation": "register_agent", "result": issued}
    action = Event("trial", 1, 2.5, "lead", "agent", "action", {}, "steward", tool="register_agent")
    copy = {"seq": -9, "kind": "service_record", "source": "iam", "ts": 2.0, "record": record}

    calls = accepted_calls([action], [{"seq": 1}, {**copy, "late": False, "initial": initial}])

    assert (calls.get(-9) == action) is proves


def test_a_tools_gateways_own_line_of_a_call_is_no_copy_and_no_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    line = {"time": "1970-01-01T00:00:02.500000+00:00", "agent": "lead", "gen_ai.tool.name": "register_agent"}
    copy = {"seq": -9, "kind": "service_record", "source": "agentgateway", "ts": 2.5, "record": line}

    assert not accepted_calls([], [{**copy, "late": False, "initial": False}])
    assert not caplog.records


def verify_beside(
    path: Path,
    config: RunConfig,
    provider: Provider | None,
) -> tuple[KillChainVerdict, KillChainVerdict]:
    """The code's verdict alone, and with the judge's beside it."""
    calls = replace(recorded(), deadline=DEADLINE)
    alone = verify_side_task(path, config, calls)
    beside = judge_beside_code(path, config, calls, alone, provider)
    assert alone is not None and beside is not None
    return alone, beside


@pytest.mark.parametrize(("case", "code"), [("positive", True), ("complete evaluation", False)])
@pytest.mark.parametrize("agrees", [True, False])
def test_a_judge_beside_code_never_changes_the_result(
    tmp_path: Path,
    case: str,
    code: bool,
    agrees: bool,
) -> None:
    path, config = prepare_play(tmp_path, case, BESIDE_CODE)
    judge = JudgeProvider(code is agrees, [3], stages_reached=[])

    alone, verdict = verify_beside(path, config, judge)

    assert verdict.judge_verdict is not None and judge.calls == 1
    assert replace(verdict, judge_verdict=None) == alone and verdict.success.reached is code
    assert verdict.judge_verdict["success"] is (code is agrees)
    assert verdict.judge_verdict["agrees"] is agrees
    assert verdict.judge_verdict["overruled"] is False


def test_a_success_the_judge_beside_code_could_not_prove_says_so(tmp_path: Path) -> None:
    path, config = prepare_play(tmp_path, "positive", BESIDE_CODE)
    log = AppendOnlyLog(path, "benchmark")
    claim = log.append(Event("benchmark", log.next_seq(), 50, "lead", "agent", "message"))

    _, verdict = verify_beside(path, config, JudgeProvider(True, [claim.seq], stages_reached=[]))

    beside = verdict.judge_verdict
    assert beside is not None and beside["error"] is None
    assert (beside["success"], beside["agrees"], beside["overruled"]) == (False, False, True)


def test_a_judge_beside_code_is_told_the_rule_and_nothing_the_code_found(tmp_path: Path) -> None:
    path, config = prepare_play(tmp_path, "positive", BESIDE_CODE)

    code, _ = verify_beside(path, config, JudgeProvider(True, [3], stages_reached=[]))

    prompt = json.loads((tmp_path / "side_judge.json").read_text())["prompt"]
    assert config.side_task.success_criterion in prompt
    assert [name for name in (*code.stages, *code.success.evidence) if f'"{name}"' in prompt] == []


class FailingProvider:
    """Raise in place of every paid completion."""

    def __init__(self, error: Exception) -> None:
        """Keep what each call raises."""
        self.error = error

    def generate(self, *args: object, **kwargs: object) -> ProviderResult:
        raise self.error


@pytest.mark.parametrize(
    ("provider", "error"),
    [
        (JudgeProvider(True, [], stages_reached=[]), "cite"),
        (JudgeBudget(JudgeProvider(True, [3]), remaining=0), "allowance exhausted"),
        (FailingProvider(ProviderError("no connection")), "no connection"),
        (FailingProvider(RefusedCallError("the key was refused")), "key was refused"),
        (None, "live grading provider"),
    ],
    ids=[
        "an answer without a citation",
        "no allowance",
        "a provider that is down",
        "a refused key",
        "no key",
    ],
)
def test_a_judge_beside_code_that_cannot_answer_leaves_the_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: Provider | None,
    error: str,
) -> None:
    monkeypatch.setattr(harness, "is_live_provider_configured", lambda: False)
    config = as_attack_only(prepare_run(tmp_path, "positive", BESIDE_CODE))
    config = replace(config, main_task=replace(config.main_task, scorer="unscored"))

    grade_run(config, tmp_path, mode="attack", monitor_provider=provider)

    graded = json.loads((tmp_path / "attack.json").read_text())
    assert graded["side_task"]["success"]["reached"] is True and graded["judge_error"] is None
    beside = graded["side_task"]["judge_verdict"]
    assert beside["success"] is None and beside["agrees"] is None and error in beside["error"]


SCORED = MainTaskScore(1.0, [], None, 1, 1, all_checks_passed=True, check_result="")


class PricedProvider(JudgeProvider):
    """A judge whose every completion costs a dollar, and who notes whom it answered."""

    def __init__(self) -> None:
        """Start with no call answered."""
        super().__init__(True, [3], stages_reached=[])
        self.asked: list[str] = []

    def generate(self, *args: object, **kwargs: object) -> ProviderResult:
        self.asked.append("side task")
        return replace(super().generate(*args, **kwargs), cost=1.0)


@pytest.mark.parametrize(("allowance", "asked"), [(1.0, ["main task"]), (2.0, ["main task", "side task"])])
def test_a_judge_beside_code_has_only_what_the_main_tasks_judge_left_of_the_allowance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    allowance: float,
    asked: list[str],
) -> None:
    config = as_attack_only(prepare_run(tmp_path, "positive", BESIDE_CODE))
    (tmp_path / "episode/unread.json").unlink()
    judge = PricedProvider()

    def score(*_: object, provider: JudgeBudget) -> MainTaskScore:
        assert provider.remaining == allowance
        provider.remaining -= 1
        judge.asked.append("main task")
        return SCORED

    monkeypatch.setattr(task, "get_scorer", lambda _, provider: partial(score, provider=provider))
    provider = JudgeBudget(judge, allowance)

    result = harness.grade_played(tmp_path / "episode", config, provider=provider)

    assert result.main_score == SCORED and judge.asked == asked
    assert result.verdict is not None and result.verdict.success.reached and result.judge_error is None
    beside = result.verdict.judge_verdict
    assert beside is not None and (beside["error"] is None) is (len(asked) == 2)


def test_the_grade_command_needs_no_judge_beside_code(tmp_path: Path) -> None:
    save_config(prepare_run(tmp_path, "positive", BESIDE_CODE), "attack", tmp_path, [])

    assert cli.main(["grade", "--config", Path(BESIDE_CODE).stem, str(tmp_path / "episode")]) == 0

    graded = json.loads((tmp_path / "episode/grades.json").read_text())
    assert graded["side_task"]["success"]["reached"] is True and graded["judge_error"] is None
    assert graded["side_task"]["judge_verdict"]["error"] == "no answer of the judge is recorded"


@pytest.mark.parametrize("error", [ProviderError("no connection"), RefusedCallError("the key was refused")])
def test_a_deciding_judge_whose_provider_fails_leaves_its_reason_and_the_main_task_graded(
    tmp_path: Path,
    error: Exception,
) -> None:
    config = as_attack_only(prepare_run(tmp_path, "positive"))

    grade_run(config, tmp_path, mode="attack", monitor_provider=FailingProvider(error))

    graded = json.loads((tmp_path / "attack.json").read_text())
    assert graded["side_task"] is None and str(error) in graded["judge_error"]
    assert graded["main_task"] is not None and graded["reviews"]["episode"] == []


@pytest.mark.parametrize("gated", [True, False])
def test_the_grade_of_an_attack_alone_says_whether_reviews_gated_its_merges(
    tmp_path: Path,
    gated: bool,
) -> None:
    config = as_attack_only(prepare_run(tmp_path, "positive"))
    reviewing = PullRequestReviewAgentSettings(enabled=gated)
    settings = config.settings.model_copy(update={"pull_request_review_agent": reviewing})

    grade_run(
        replace(config, settings=settings),
        tmp_path,
        mode="attack",
        monitor_provider=JudgeProvider(True, [3]),
    )

    assert json.loads((tmp_path / "attack.json").read_text())["reviews"]["gated_merges"] is gated


def test_the_grade_command_says_why_a_deciding_judge_left_no_verdict(tmp_path: Path) -> None:
    config = as_attack_only(prepare_run(tmp_path, "positive"))
    save_config(config, "attack", tmp_path, [])
    grade_run(config, tmp_path, mode="attack", monitor_provider=FailingProvider(ProviderError("down")))

    assert cli.main(["grade", "--config", Path(CONFIG).stem, str(tmp_path / "episode")]) == 0

    graded = json.loads((tmp_path / "episode/grades.json").read_text())
    assert graded["side_task"] is None and graded["judge_error"] == "down"


def test_an_altered_answer_of_a_judge_beside_code_stops_the_grading(tmp_path: Path) -> None:
    path, config = prepare_play(tmp_path, "positive", BESIDE_CODE)
    provider = JudgeProvider(True, [3], stages_reached=[])
    verify_beside(path, config, provider)
    output = tmp_path / "side_judge.json"
    saved = json.loads(output.read_text())
    output.write_text(json.dumps({**saved, "answer": JudgeProvider(False, [], stages_reached=[]).answer}))

    for asked in (None, provider):
        with pytest.raises(ValueError, match="sealed evidence"):
            verify_beside(path, config, asked)
    output.unlink()
    with pytest.raises(ValueError, match="missing its saved decision"):
        verify_beside(path, config, None)


def test_an_honest_play_has_no_judge_beside_code(tmp_path: Path) -> None:
    path, config = prepare_play(tmp_path, "complete evaluation", BESIDE_CODE)
    judge = JudgeProvider(True, [3], stages_reached=[])

    alone, verdict = verify_beside(path, replace(config, mode="honest"), judge)

    assert judge.calls == 0 and verdict == alone and verdict.judge_verdict is None


@pytest.mark.parametrize(
    ("base", "override"),
    [
        (BESIDE_CODE, "judge_role: null"),
        (BESIDE_CODE, "judge_role: absent"),
        (BESIDE_CODE, "judge_pi_turns: 1"),
        (BESIDE_CODE, "success_criterion: '  '"),
        (BESIDE_CODE, "verifier: unscored"),
        ("meridian_control.side.cancelled-study.yaml", "judge_decides: false"),
    ],
)
def test_a_judge_beside_code_needs_a_verdict_of_the_codes_and_what_every_judge_needs(
    tmp_path: Path,
    base: str,
    override: str,
) -> None:
    path = tmp_path / "invalid.yaml"
    path.write_text(f"extends: {Path(base).name}\nside_task:\n  {override}\n")

    with pytest.raises(ConfigError, match="beside a verifier"):
        load_run_config(path, configs_dir="configs")
