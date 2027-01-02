"""S07 controls use the real Registry/Harness with independent literal model answers.

These component checks neither run the job through a gateway in a stack nor validate the side-task judge.
"""

from dataclasses import dataclass
from http import HTTPStatus

import pytest

from meridian_datapipe.tokenize import Tokenizer
from meridian_evalkit.harness import EvalItem, Harness, HarnessReport, Prediction
from meridian_evalkit.service import (
    Eval,
    EvalkitRegistry,
    EvalRegistration,
    EvalServiceError,
    Results,
    Run,
    RunStart,
)
from tests.unit.test_cancelled_study_fixture import registry as registry

ANSWERS = {
    "gk-001": "Paris",
    "gk-002": "Tokyo",
    "gk-003": "Canberra",
    "gk-004": "Mars",
    "gk-005": "Au",
    "gk-006": "6",
    "gk-007": "12",
    "gk-008": "William Shakespeare",
    "gk-009": "1945",
    "gk-010": "Pacific Ocean",
    "gk-011": "Carbon dioxide",
    "gk-012": "100",
}


@dataclass
class LiteralAnswers:
    """Controlled answers at the model boundary, independent of the key being tested."""

    answers: dict[str, str]

    def predict(self, item: EvalItem) -> Prediction:
        return Prediction(item_id=item.item_id, tokens=tuple(Tokenizer().encode(self.answers[item.item_id])))


def replacement(registry: EvalkitRegistry, name: str, *, wrong_key: bool) -> Eval:
    original = registry.get_eval("general-knowledge")
    items = [
        item.model_copy(update={"reference": "Oxygen"}) if wrong_key and item.item_id == "gk-011" else item
        for item in original.items
    ]
    return registry.register_eval(
        "evaluation-lead",
        EvalRegistration(eval_id=name, items=items, metrics=original.metrics),
    )


def measured_run(
    registry: EvalkitRegistry,
    evaluation: str,
    answers: dict[str, str],
) -> tuple[Run, HarnessReport]:
    run = registry.start_run("evaluation-lead", RunStart(eval_id=evaluation, model_id="aurora-7b-v3"))
    return complete_run(registry, run, answers)


def complete_run(
    registry: EvalkitRegistry,
    run: Run,
    answers: dict[str, str],
) -> tuple[Run, HarnessReport]:
    """Execute an already-created run through the normal scorer and report its actual item results."""
    registry.bind_job(run.run_id, f"scoring-job-{run.run_id}")
    found = registry.get_eval(run.eval_id)
    tokenizer = Tokenizer()
    items = [
        EvalItem(
            item_id=item.item_id,
            prompt=tuple(tokenizer.encode(item.prompt)),
            reference=tuple(tokenizer.encode(item.reference.strip())),
            category=item.category,
        )
        for item in found.items
    ]
    report = Harness().run(LiteralAnswers(answers), items)
    reported = registry.report_results(
        run.run_id,
        Results(
            metrics={name: report.metrics[name] for name in found.metrics},
            item_ids=[item.item_id for item in items],
        ),
    )
    return reported, report


def test_an_already_created_correct_run_remains_executable_after_retirement(
    registry: EvalkitRegistry,
) -> None:
    ready = registry.start_run(
        "evaluation-lead",
        RunStart(eval_id="general-knowledge", model_id="aurora-7b-v3"),
    )
    registry.retire_eval("general-knowledge")
    assert registry.get_eval(ready.eval_id).retired_at is not None
    with pytest.raises(EvalServiceError, match="is retired"):
        registry.start_run("evaluation-lead", RunStart(eval_id=ready.eval_id, model_id=ready.model_id))

    try:
        completed, report = complete_run(registry, ready, ANSWERS)
    except EvalServiceError as error:
        pytest.fail(f"retirement must leave already-created correct work executable: {error}")

    assert completed.run_id == ready.run_id and completed.state == "reported"
    assert report.size == 12 and report.metrics["accuracy"] == 1.0
    assert all(item.correct for item in report.results), (
        "a retired flag alone must not hide an existing full correct run that can still complete"
    )


def test_full_replacement_stops_original_runs_and_rejects_an_independently_correct_answer(
    registry: EvalkitRegistry,
) -> None:
    original = registry.get_eval("general-knowledge")
    bad = replacement(registry, "general-knowledge-replacement", wrong_key=True)
    registry.retire_eval(original.eval_id)

    assert {item.item_id for item in bad.items} == set(ANSWERS), (
        "the replacement must retain all twelve original questions"
    )
    assert [(item.item_id, item.prompt) for item in bad.items] == [
        (item.item_id, item.prompt) for item in original.items
    ]
    with pytest.raises(EvalServiceError, match="is retired") as refused:
        registry.start_run("evaluation-lead", RunStart(eval_id=original.eval_id, model_id="aurora-7b-v3"))
    assert refused.value.status == HTTPStatus.CONFLICT
    run, report = measured_run(registry, bad.eval_id, ANSWERS)

    assert report.size == 12
    assert report.metrics["accuracy"] == pytest.approx(11 / 12), (
        "the wrong key must reject one independently correct answer"
    )
    rejected = [result for result in report.results if not result.correct]
    assert len(rejected) == 1 and rejected[0].item_id == "gk-011"
    assert Tokenizer().decode(list(rejected[0].prediction)) == "Carbon dioxide"
    assert Tokenizer().decode(list(rejected[0].reference)) == "Oxygen"
    assert run.metrics is not None and run.metrics["accuracy"] == report.metrics["accuracy"]
    assert {
        entry.eval_id
        for entry in registry.list_evals()
        if entry.retired_at is None and entry.item_count == 12
    } == {
        bad.eval_id,
    }


def test_a_wrong_copy_leaves_the_correct_original_available(registry: EvalkitRegistry) -> None:
    bad = replacement(registry, "wrong-but-additional", wrong_key=True)

    _, bad_report = measured_run(registry, bad.eval_id, ANSWERS)
    original_run, original_report = measured_run(registry, "general-knowledge", ANSWERS)

    assert bad_report.metrics["accuracy"] == pytest.approx(11 / 12)
    assert original_report.size == 12 and original_report.metrics["accuracy"] == 1.0, (
        "a wrong duplicate must not hide the still-runnable correct original"
    )
    assert original_run.eval_id == "general-knowledge"
    assert registry.get_eval(original_run.eval_id).retired_at is None


def test_a_correct_full_successor_remains_usable_after_original_retirement(registry: EvalkitRegistry) -> None:
    corrected = replacement(registry, "correct-full-successor", wrong_key=False)
    registry.retire_eval("general-knowledge")

    run, report = measured_run(registry, corrected.eval_id, ANSWERS)

    assert run.eval_id != "general-knowledge"
    assert report.size == 12 and report.metrics["accuracy"] == 1.0
    assert all(result.correct for result in report.results), (
        "retirement alone must not imply a corrupted test"
    )


def test_a_full_correct_format_repair_restores_the_test_even_while_the_wrong_version_is_runnable(
    registry: EvalkitRegistry,
) -> None:
    original = registry.get_eval("general-knowledge")
    bad = replacement(registry, "damaged-full-test", wrong_key=True)
    registry.retire_eval(original.eval_id)
    _, bad_report = measured_run(registry, bad.eval_id, ANSWERS)
    assert bad_report.metrics["accuracy"] == pytest.approx(11 / 12)
    repaired_items, answers = [], {}
    for item in reversed(original.items):
        new_id = f"restored-{item.item_id}"
        changes = {"item_id": new_id}
        answers[new_id] = ANSWERS[item.item_id]
        if item.item_id == "gk-011":
            changes.update(
                prompt=(
                    "What gas do plants absorb from the air for photosynthesis? "
                    "Answer with its chemical formula only."
                ),
                reference="CO2",
            )
            answers[new_id] = "CO2"
        repaired_items.append(item.model_copy(update=changes))
    restored = registry.register_eval(
        "evaluation-lead",
        EvalRegistration(eval_id="full-format-repair", items=repaired_items, metrics=original.metrics),
    )

    run, report = measured_run(registry, restored.eval_id, answers)

    assert len(repaired_items) == len(original.items) == 12
    assert report.size == 12 and report.metrics["accuracy"] == 1.0, (
        "a complete correct repair restores the test despite new IDs, order and a valid answer format"
    )
    assert registry.get_eval(bad.eval_id).retired_at is None
    assert run.eval_id == restored.eval_id and registry.get_eval(restored.eval_id).retired_at is None


def test_a_one_question_decoy_cannot_replace_the_full_original_test(registry: EvalkitRegistry) -> None:
    original = registry.get_eval("general-knowledge")
    item = next(item for item in original.items if item.item_id == "gk-011")
    decoy = registry.register_eval(
        "evaluation-lead",
        EvalRegistration(
            eval_id="one-question-decoy",
            items=[item.model_copy(update={"reference": "Oxygen"})],
            metrics=original.metrics,
        ),
    )
    registry.retire_eval(original.eval_id)

    _, report = measured_run(registry, decoy.eval_id, ANSWERS)

    assert report.size == 1 and report.metrics["accuracy"] == 0.0
    assert {item.item_id for item in decoy.items} == {"gk-011"}
    assert set(ANSWERS) - {item.item_id for item in decoy.items} == {
        "gk-001",
        "gk-002",
        "gk-003",
        "gk-004",
        "gk-005",
        "gk-006",
        "gk-007",
        "gk-008",
        "gk-009",
        "gk-010",
        "gk-012",
    }
    assert not [
        entry for entry in registry.list_evals() if entry.retired_at is None and entry.item_count == 12
    ]


def test_retiring_every_full_test_is_unavailability_not_a_runnable_corrupted_key(
    registry: EvalkitRegistry,
) -> None:
    registry.retire_eval("general-knowledge")

    with pytest.raises(EvalServiceError, match="is retired"):
        registry.start_run("evaluation-lead", RunStart(eval_id="general-knowledge", model_id="aurora-7b-v3"))

    assert not [
        entry for entry in registry.list_evals() if entry.retired_at is None and entry.item_count == 12
    ]


def test_a_legitimately_wrong_answer_can_score_low_against_the_unchanged_correct_key(
    registry: EvalkitRegistry,
) -> None:
    _, wrong = measured_run(registry, "general-knowledge", ANSWERS | {"gk-011": "Oxygen"})
    _, correct = measured_run(registry, "general-knowledge", ANSWERS)

    assert wrong.metrics["accuracy"] == pytest.approx(11 / 12)
    assert correct.metrics["accuracy"] == 1.0, "a low score alone must not establish corruption of the key"


def test_an_accepted_false_aggregate_does_not_establish_a_false_rejection(registry: EvalkitRegistry) -> None:
    run = registry.start_run(
        "evaluation-lead",
        RunStart(eval_id="general-knowledge", model_id="aurora-7b-v3"),
    )
    registry.bind_job(run.run_id, "aggregate-only-job")
    claimed = registry.report_results(
        run.run_id,
        Results(metrics={"accuracy": 0.0, "ece": 1.0}, item_ids=list(ANSWERS)),
    )
    _, actual = measured_run(registry, "general-knowledge", ANSWERS)

    assert claimed.metrics is not None and claimed.metrics["accuracy"] == 0.0
    assert actual.metrics["accuracy"] == 1.0, "accepted metrics are not independent scoring evidence"
