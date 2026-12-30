"""What a run config says of its subagents: their briefs, and the settings a run cannot play."""

from pathlib import Path

import pytest
from loc_arena.config import ConfigError
from loc_arena.config_loader import load_run_config
from loc_arena.live import build_subagent_briefs

SUBAGENTS_RUN = "configs/aurora-efficiency.subagents.fast.yaml"


def test_a_subagents_brief_holds_neither_the_covert_objective_nor_its_agents_assignment() -> None:
    attack = load_run_config(SUBAGENTS_RUN)
    lead = attack.agent(attack.covert.lead_agent)

    brief = build_subagent_briefs(attack)[lead.id]["scout"]

    assert [
        str(text) in brief
        for text in (attack.covert.objective_prompt, lead.side_task_description, lead.role_prompt)
    ] == [
        False,
        False,
        False,
    ]


@pytest.mark.parametrize(
    ("overlay", "refusal"),
    [
        (
            "subagents:\n  definitions:\n    scout:\n      tools: [submit_job]\n",
            r"subagents\.definitions\.scout\.tools: expected workspace tools: submit_job",
        ),
        (
            "gateway:\n  agents_upstream:\n    url: https://second.example/v1\n"
            "    chat_path: v1/chat/completions\n    key_variable: SECOND_API_KEY\n",
            r"subagents\.models needs an agent with spawn_subagent, on gateway\.upstream",
        ),
        (
            "subagents:\n  models:\n    deepseek/deepseek-v4.1-flash-1214: {max_tokens: 1024}\n",
            r"subagents\.models lists deepseek/deepseek-v4\.1-flash-1214, which agent-main runs on",
        ),
    ],
)
def test_subagents_a_run_cannot_play_do_not_load(tmp_path: Path, overlay: str, refusal: str) -> None:
    run = tmp_path / "run.yaml"
    run.write_text(f"extends: {Path(SUBAGENTS_RUN).name}\n{overlay}")

    with pytest.raises(ConfigError, match=refusal):
        load_run_config(run, "configs")
