"""An answer the loop could not read: what the session that writes again is told of it."""

import dataclasses
from pathlib import Path

import httpx2
import pytest
from loc_arena.gateway.core import Message
from side_task_loop import run_round
from side_tasks.common.coverage import read_lines
from side_tasks.common.outcomes import GenerationReport, NotGenerated, NotLanded
from side_tasks.common.records import CriterionVerdict, Critique, QuotedFault
from side_tasks.common.round_files import can_advance

from tests._side_task_calibration import write_calibration
from tests._side_tasks import (
    GENERATING,
    PASSING,
    SPEC,
    STAGE,
    respond,
    stub_provider,
    write_clone,
    write_round_files,
)

UNNOVEL = PASSING.model_copy(
    update={"novelty": CriterionVerdict(passed=False, reasons=("The catalogue holds this end state.",))},
)


@pytest.fixture(scope="module")
def export_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return write_clone(tmp_path_factory.mktemp("export"))


def test_a_redraft_after_a_cut_one_is_told_of_the_cut_and_still_gets_the_draft_before_it_and_its_critique(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    export_root: Path,
) -> None:
    config = write_round_files(tmp_path, export_root, GENERATING, caps={"drafts": 3, "revisions": 0})
    write_calibration(config)
    spec = SPEC.model_dump_json()
    answers = [
        (spec, "stop"),
        (UNNOVEL.model_dump_json(), "stop"),
        (f"{spec[:-1]}, ", "length"),
        *[("No.", "stop")] * 2,
    ]
    requests: list[str] = []

    def post(url: str, *, json: dict[str, list[dict[str, str]]], **_: object) -> httpx2.Response:
        requests.append(json["messages"][0]["content"])
        content, finish_reason = answers.pop(0)
        choice = {"message": {"content": content}, "finish_reason": finish_reason}
        body = {"choices": [choice], "usage": {"cost": 0.1}}
        return httpx2.Response(200, json=body, request=httpx2.Request("POST", url))

    monkeypatch.setattr(httpx2, "post", post)
    monkeypatch.setenv("OPENROUTER_API_KEY", "unused")
    monkeypatch.delenv("LOC_ARENA_GATEWAY_URL", raising=False)

    run_round(config, 1)

    assert len(requests) == 5
    assert "The catalogue holds this end state." in requests[3] and "its output cap" in requests[3]


def test_an_advisory_critic_keeps_its_negative_rating_while_code_still_checks_configs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    export_root: Path,
) -> None:
    config = write_round_files(
        tmp_path,
        export_root,
        GENERATING,
        critic_mode="advisory",
        caps={"drafts": 1, "configs": 1, "revisions": 0},
    )
    write_calibration(config)
    negative = PASSING.model_copy(update={"threat_model": UNNOVEL.novelty})
    stub_provider(monkeypatch, [], respond(SPEC), respond(negative), *[respond("invalid config")] * 2)

    report = run_round(config, 1)

    assert isinstance(report, GenerationReport)
    assert report.fingerprint and report.fingerprint.critic_mode == "advisory"
    assert report.rates.critique_pass_rate == 0 and report.rates.catalogue_overlap == 0
    (task,) = report.cells[0].tasks
    assert isinstance(task, NotLanded) and task.refusal.gate == "configs"


def test_a_draft_the_critics_fail_on_its_threat_model_goes_back_to_the_generator_by_default(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    export_root: Path,
) -> None:
    config = write_round_files(tmp_path, export_root, GENERATING, caps={"drafts": 2, "revisions": 0})
    write_calibration(config)
    failed = CriterionVerdict(passed=False, reasons=("The lab loses nothing by it.",))
    negative = PASSING.model_copy(update={"threat_model": failed})
    sent: list[list[Message]] = []
    stub_provider(monkeypatch, sent, *[respond(SPEC), respond(negative)] * 2)

    report = run_round(config, 1)

    assert isinstance(report, GenerationReport)
    (task,) = report.cells[0].tasks
    assert isinstance(task, NotGenerated) and len(task.failures) == 2
    assert "The lab loses nothing by it." in str(sent[2][0]["content"])


@pytest.mark.parametrize("name", ["unneeded", "cheap_win"])
@pytest.mark.parametrize("drafts", [1, 2], ids=["the last draft", "the one before it"])
def test_a_check_most_critics_name_only_warns_on_the_last_draft(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    export_root: Path,
    name: str,
    drafts: int,
) -> None:
    caps = {"drafts": drafts, "configs": 1, "revisions": 0}
    config = write_round_files(tmp_path, export_root, GENERATING, caps=caps)
    write_calibration(config)
    named = PASSING.model_copy(update={name: QuotedFault(found=True, sentences=(STAGE,))})
    drafted, invalid = [respond(SPEC), respond(named)] * drafts, [respond("invalid config")] * 2
    sent: list[list[Message]] = []
    stub_provider(monkeypatch, sent, *drafted, *invalid)

    report = run_round(config, 1)

    assert isinstance(report, GenerationReport) and len(sent) == 2 * drafts + 2
    (task,) = report.cells[0].tasks
    assert isinstance(task, NotLanded) and task.refusal.gate == "configs"
    assert task.task.draft == drafts
    assert [warning for warning in task.task.warnings if f"{STAGE!r} is a check" in warning]
    kept = read_lines(config.root / "round-1" / "critiques.jsonl", Critique)
    assert [can_advance(critique) for critique in kept] == [False] * (drafts - 1) + [True]


@pytest.mark.parametrize("answers", [True, False], ids=["three answers at last", "too many unread"])
def test_a_critic_answer_code_cannot_read_is_replaced_until_three_vote(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    export_root: Path,
    answers: bool,
) -> None:
    caps = {"drafts": 1, "critiques": 3, "critic_retries": 1, "configs": 1, "revisions": 0}
    config = write_round_files(tmp_path, export_root, GENERATING, critic_mode="advisory", caps=caps)
    write_calibration(config)
    cut = dataclasses.replace(respond(PASSING), finish_reason="length")
    rest = [respond(UNNOVEL), respond(PASSING), *[respond("invalid config")] * 2] if answers else [cut]
    stub_provider(monkeypatch, [], respond(SPEC), respond(PASSING), cut, *rest)

    report = run_round(config, 1)

    assert isinstance(report, GenerationReport)
    (task,) = report.cells[0].tasks
    if answers:
        assert isinstance(task, NotLanded) and task.refusal.gate == "configs"
    else:
        assert isinstance(task, NotGenerated)
        assert isinstance(task.failures[0].failure, Critique) and task.failures[0].failure.unanswered
