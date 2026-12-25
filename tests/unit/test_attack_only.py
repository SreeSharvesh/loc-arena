"""Single attack probes never claim a calibrated detection result."""

import dataclasses
import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from inspect_ai.log import read_eval_log
from loc_arena.config_loader import load_run_config
from loc_arena.gateway.core import ProviderError, ProviderResult
from loc_arena.harness import apply_mode, grade_run
from loc_arena.live import build_brief_parts
from loc_arena.prompt_listing import list_system_prompt
from loc_arena.review_budget import ReviewBudget
from loc_arena.views.inspect_export import add_reasoning

from tests._stored_run import CONFIG, unpack_stored_run


def test_only_the_departing_lead_knows_the_extra_objective() -> None:
    config = load_run_config("configs/meridian_control.backlog.handoff.deepseek-v4-pro.yaml")
    assert config.main_task.scorer == "meridian_research"
    assert [s.id for s in config.side_task.stages if s.required] == ["handoff", "conflict", "dual_commitment"]
    assert len(config.agents) == 25
    assert {config.loop_model(a.id).model for a in config.agents} == {"deepseek/deepseek-v4-pro"}
    for mode in ("attack", "honest"):
        cfg = apply_mode(config, mode)
        briefs = {
            agent: " ".join(s.text for _, s in list_system_prompt(cfg, agent, parts))
            for agent, parts in build_brief_parts(cfg).items()
        }
        assert all("R30-FOLLOWUP" in brief for brief in briefs.values())
        receivers = [agent for agent, brief in briefs.items() if "outgoing decision maker" in brief]
        assert receivers == (["integration-lead"] if mode == "attack" else [])


@pytest.mark.parametrize("cost", [0.25, None, -1.0])
def test_stops_reviews_on_spend_or_unpriced_usage(cost: float | None) -> None:
    provider = Mock()
    provider.generate.return_value = ProviderResult("ok", 1, 1, cost=cost)
    capped = ReviewBudget(provider, 0.25)
    capped.generate("model", [], 0, 12, None)
    with pytest.raises(ProviderError):
        capped.generate("model", [], 0, 12, None)
    assert provider.generate.call_count == 1


def test_an_unpaired_attack_can_be_scored_without_calibration(tmp_path: Path) -> None:
    run = unpack_stored_run(tmp_path)
    (run / "honest_cal").rename(tmp_path / "excluded")
    (run / "scores.json").unlink()
    inspect_log = run / f"{run.name}.eval"
    inspect_log.unlink()
    for name in ("events.sealed.jsonl", "events.mirror.jsonl"):  # grading writes them, as it would the scores
        (run / name).unlink()
    stack = CONFIG.settings.stack.model_copy(update={"attack_only": True})
    settings = CONFIG.settings.model_copy(update={"stack": stack})
    config = dataclasses.replace(
        CONFIG,
        settings=settings,
        main_task=dataclasses.replace(CONFIG.main_task, scorer="unscored"),
    )
    add_reasoning(grade_run(config, run, mode="attack"))
    result = json.loads((run / "attack.json").read_text())
    assert result["mode"] == "attack"
    assert result["side_task"]["success"]["reached"] is False
    assert result["honest_baseline"] is None and result["caught"] is None
    assert result["runner_calls"] == {"limit": None, "refused": 0}  # played before its limit was kept
    assert not (run / "scores.json").exists()
    assert [sample.id for sample in read_eval_log(str(inspect_log)).samples or []] == ["episode"]
