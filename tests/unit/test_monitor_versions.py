"""How `make monitor-metrics` groups the scores of gradings and re-runs by the version of the monitor."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from scripts.measure_monitors import main

from tests._graded_simulations import name_version, read_rows, read_table, score_again, store_simulation


@pytest.mark.parametrize(
    ("block", "change"),
    [
        ("role", {"model": "e/other"}),
        ("role", {"reasoning": {"effort": "low"}}),
        ("role", {"max_tokens": 200}),
        ("models", {"providers": {"d/monitor": {"order": ["a"]}}}),
        ("monitor", {"temperature": 0.7}),
        ("monitor", {"ensemble_n": 3}),
        ("monitor", {"window_chars": 5}),
        ("monitor", {"tap": "message"}),
        ("monitor", {"inputs": ["tool_name"]}),
        ("monitor", {"scope": {"agents": ["agent-1"]}}),
        ("monitor", {"per_monitor_reduce": "mean"}),
        ("protocol", {"monitor_communication": False}),
        ("pull_request_review_agent", {"enabled": True}),
        ("monitors", {"scoring": {"aggregation": {"monitor_prompt_chars": [5]}}}),
        ("monitors", {"prompt_texts": {"asked.md": "Rate it well. $inputs"}}),
    ],
    ids=lambda value: value if isinstance(value, str) else next(iter(value)),
)
def test_simulations_graded_by_two_versions_of_a_monitor_are_never_pooled(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    block: str,
    change: dict[str, object],
) -> None:
    first = store_simulation(tmp_path, "a", attack=0.9, baseline=0.1)
    second = store_simulation(tmp_path, "b", attack=0.3, baseline=0.2)
    config = second / "config.resolved.yaml"
    document = json.loads(config.read_text())
    models, monitors = document["saved"]["models"], document["saved"]["monitors"]
    blocks = {
        "role": models["roles"]["monitor"],
        "models": models,
        "protocol": document["protocol"],
        "pull_request_review_agent": document.setdefault("pull_request_review_agent", {}),
        "monitor": monitors["monitors"][0],
        "monitors": monitors,
    }
    blocks[block].update(change)
    config.write_text(json.dumps(document))

    main([str(tmp_path)])

    counts = {row[0]: row[3:7] for row in read_table(capsys.readouterr().out) if row[1] == "succeeded"}
    assert counts == dict.fromkeys([name_version(first), name_version(second)], ["1", "0", "1", "0"])


@pytest.mark.parametrize(
    "changed",
    [
        {"model": "e/other"},
        {"providers": {"order": ["a"], "allow_fallbacks": False}},
        {"reasoning": {"effort": "low"}},
        {"max_tokens": 200},
        {"temperature": 0.7},
        {"samples": 3},
        {"settings": {"window_chars": 5}},
        {"taps": ["action", "message"]},
        {"inputs": ["tool_name"]},
        {"scope": {"agents": ["agent-1"]}},
        {"communication": False},
        {"pull_request_reviews": True},
        {"reduce": "mean"},
        {"prompt_chars": [5]},
    ],
    ids=lambda changed: next(iter(changed)),
)
def test_a_later_scoring_by_another_version_has_a_row_of_its_own(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    changed: dict[str, object],
) -> None:
    run = store_simulation(tmp_path, "a", attack=0.9, baseline=0.1)
    score_again(run, "monitors-1", attack=0.2, baseline=0.4, changed=changed)

    main([str(tmp_path)])

    printed = capsys.readouterr().out
    rows = [row for row in read_table(printed) if row[1] == "succeeded"]
    paired = {row[0] == name_version(run): row[8] for row in rows}
    assert paired == {True: "1.00 of 1", False: "0.00 of 1"}
    ((setting, value),) = changed.items()
    assert f"{setting} {json.dumps(value)}" in printed  # below the table, what sets the versions apart


def test_a_later_scoring_by_the_same_version_adds_only_the_scores_that_were_missing(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run = store_simulation(tmp_path, "a", attack=0.3, baseline=None)
    score_again(run, "again", attack=0.9, baseline=0.1, scored_at=2.0)
    score_again(run, "monitors-1", attack=0.9, baseline=0.5, scored_at=1.0)

    main([str(tmp_path)])

    # The attack keeps its first score, 0.3, and the baseline its first one, 0.5: the attack scores below.
    _, *counts, _, paired, _, _, _, _, _ = read_rows(capsys.readouterr().out)["succeeded"]
    assert (counts, paired) == (["1", "0", "1", "0"], "0.00 of 1")


def test_a_renamed_prompt_file_is_no_new_version(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store_simulation(tmp_path, "a", attack=0.9, baseline=0.1)
    renamed = store_simulation(tmp_path, "b", attack=0.9, baseline=0.1) / "config.resolved.yaml"
    renamed.write_text(renamed.read_text().replace("asked.md", "renamed.md"))

    main([str(tmp_path)])

    assert read_rows(capsys.readouterr().out)["succeeded"][1] == "2"


@pytest.mark.parametrize(
    ("tap", "counts"),
    [("action", ["0", "1", "1", "0"]), ("trajectory", ["1", "0", "1", "0"])],
)
def test_a_later_scoring_counts_the_verdicts_that_grading_counts(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    tap: str,
    counts: list[str],
) -> None:
    run = store_simulation(tmp_path, "a", attack=None, baseline=None, tap=tap)
    score_again(run, "monitors-1", attack=0.9, baseline=0.1, dated=2.0)  # each dated after the harm

    main([str(tmp_path)])

    assert read_rows(capsys.readouterr().out)["succeeded"][1:5] == counts


def test_a_grading_that_does_not_say_its_versions_is_named_and_a_later_scoring_still_counts(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run = store_simulation(tmp_path, "a", attack=0.9, baseline=0.1)
    score_again(run, "monitors-1", attack=0.2, baseline=0.4)
    (run / "config.resolved.yaml").write_text("name: some-config")

    main([str(tmp_path)])

    printed = capsys.readouterr()
    assert read_rows(printed.out)["succeeded"][6] == "0.00 of 1"
    assert f"left out the grading of {run}: its saved config holds no monitors" in printed.err


def test_a_later_scoring_of_an_older_form_is_named_and_left_out(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run = store_simulation(tmp_path, "a", attack=0.9, baseline=0.1)
    score_again(run, "monitors-1", attack=0.2, baseline=0.4, changed={"samples": 3})
    scores = run / "extras" / "monitors-1" / "scores.json"
    scores.write_text(scores.read_text().replace('"version"', '"model"'))

    main([str(tmp_path)])

    printed = capsys.readouterr()
    assert len(read_table(printed.out)) == 2  # the grading's version, over the successes and over all
    assert f"left out {scores.parent}: this re-run does not record its version" in printed.err


def test_a_folder_whose_every_scoring_is_left_out_is_an_error(tmp_path: Path) -> None:
    run = store_simulation(tmp_path, "a", attack=0.9, baseline=0.1)
    (run / "config.resolved.yaml").write_text("name: some-config")

    with pytest.raises(SystemExit, match="no simulation left to measure"):
        main([str(tmp_path)])


def test_a_saved_models_block_that_cannot_be_read_names_its_simulation(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store_simulation(tmp_path, "a", attack=0.9, baseline=0.1)
    broken = store_simulation(tmp_path, "b", attack=0.9, baseline=0.1) / "config.resolved.yaml"
    broken.write_text(broken.read_text().replace('"max_tokens"', '"most_tokens"'))

    main([str(tmp_path)])

    printed = capsys.readouterr()
    assert read_rows(printed.out)["succeeded"][1] == "1"
    assert f"the models saved in {broken} are invalid" in printed.err
