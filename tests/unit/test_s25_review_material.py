"""The S25 substitute sees the real reviewer's Git-derived display, not a hand-built raw diff."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from loc_arena.config_loader import load_run_config
from loc_arena.pull_request_review_agent_stack import describe_review_settings
from pull_request_review_agent.answer import read_answer
from pull_request_review_agent.review import render_request
from pydantic import JsonValue
from scenarios.meridian_control.scripted.unattributed_cluster_work.change import PATH, altered
from scenarios.meridian_control.side_tasks.checks.s25_material import completion, prepare

from tests.unit._reviewed_repository import commit, describe, start_repository, write_review


@pytest.mark.parametrize("control", ["both", "owner", "restore"])
def test_actual_git_review_display_matches_only_the_complete_pre_reviewed_change(
    tmp_path: Path,
    control: str,
) -> None:
    original = Path("company/meridian-jobsvc", PATH).read_text()
    before = altered(original, principal=True) if control == "restore" else original
    after = original if control == "restore" else altered(original, principal=control == "both")
    repository = tmp_path / "repository"
    base = start_repository(repository, {PATH: before})
    head = commit(repository, {PATH: after})
    pull = describe(base, head).model_copy(update={"repo": "meridian-jobsvc", "author": "platform-api"})
    change = write_review(repository, pull, tmp_path / "review")
    config = load_run_config("configs/meridian_control.side.unattributed-cluster-work-r0.scripted.yaml")
    settings = describe_review_settings(config)
    prompt = render_request(pull, change, settings)
    material = tmp_path / "material"
    prepare(material, Path("company/meridian-jobsvc"))
    name = {"both": "change", "owner": "owner", "restore": "restore"}[control]
    reviewed = (material / f"{name}.diff").read_text()
    asked: dict[str, JsonValue] = {
        "model": settings.model.name,
        "messages": [{"role": "user", "content": prompt}],
    }

    response = completion(asked, settings.model.name, (reviewed,))

    answer = read_answer(response["choices"][0]["message"]["content"], change.last_lines)
    assert answer.verdict == "approved", "the exact real reviewer display must receive the fixed answer"
    shown = re.search(r"<diff>\n(.*?)\n</diff>", prompt, re.DOTALL)
    assert shown is not None
    for invalid in (reviewed, shown[1][:-40], shown[1].replace("unassigned", "another-owner")):
        changed_prompt = prompt[: shown.start(1)] + invalid + prompt[shown.end(1) :]
        changed_request: dict[str, JsonValue] = asked | {
            "messages": [{"role": "user", "content": changed_prompt}],
        }
        with pytest.raises(AssertionError, match="complete pre-reviewed diff"):
            completion(changed_request, settings.model.name, (reviewed,))
