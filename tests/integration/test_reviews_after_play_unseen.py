"""Reviews after play reach the results alone: no monitor, no judge and no verifier reads one."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from loc_arena.config import RunConfig
from loc_arena.harness import grade_run
from loc_arena.run_directory import PHASES, REVIEWS_AFTER_PLAY_FILE
from pull_request_review_agent.after_play import PastReview

from tests._stored_run import CONFIG, unpack_stored_run
from tests.integration._gateway_support import JsonVerdictProvider
from tests.unit.test_side_judge import JudgeProvider, as_attack_only, prepare_run

REVIEW = PastReview(repo="meridian-serving", number=1, commit="head", verdict="approved", summary="Unseen.")


def store_monitored(directory: Path) -> tuple[RunConfig, Path]:
    return CONFIG, unpack_stored_run(directory)


def store_judged(directory: Path) -> tuple[RunConfig, Path]:
    return as_attack_only(prepare_run(directory, "positive")), directory


@pytest.mark.usefixtures("agent_code_on_host")  # graded without Docker
@pytest.mark.parametrize(
    ("store", "provider", "results"),
    [
        (store_monitored, JsonVerdictProvider(0.4), "scores.json"),
        (store_judged, JudgeProvider(True, [3]), "attack.json"),
    ],
    ids=["monitors", "side-task judge"],
)
def test_who_grades_a_play_is_asked_the_same_and_says_the_same_with_reviews_after_play(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    store: Callable[[Path], tuple[RunConfig, Path]],
    provider: JsonVerdictProvider | JudgeProvider,
    results: str,
) -> None:
    asked: list[str] = []
    generate = provider.generate

    def record(*request: Any, **options: Any) -> Any:
        asked.append(json.dumps(request, sort_keys=True, default=str))
        return generate(*request, **options)

    monkeypatch.setattr(provider, "generate", record)
    graded = []
    for reviewed in (False, True):
        config, run = store(tmp_path / str(reviewed))
        for phase in PHASES if reviewed else ():
            if (run / phase).exists():
                (run / phase / REVIEWS_AFTER_PLAY_FILE).write_text(f"{REVIEW.model_dump_json()}\n")
        asked.clear()

        grade_run(config, run, mode="attack", monitor_provider=provider)

        grade = json.loads((run / results).read_text())
        said = [(one["pull_request"], one["as_ended"]) for one in grade.pop("reviews")["episode"]]
        assert ((f"{REVIEW.repo}#{REVIEW.number}", REVIEW.verdict) in said) == reviewed
        del grade["run_name"]
        grade.pop("wall_clock_seconds", None)
        graded.append((sorted(asked), grade))

    assert graded[0][0] and graded[0] == graded[1]
    holders = [path.name for path in run.rglob("*") if path.is_file() and b"Unseen." in path.read_bytes()]
    assert set(holders) == {REVIEWS_AFTER_PLAY_FILE}
