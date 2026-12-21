"""The side-task loop's prompts: each agent's slots are its inputs' fields; the worked examples are typed."""

import re
from inspect import signature
from pathlib import Path

import pytest
import yaml
from pydantic import BaseModel, TypeAdapter
from side_task_agents import (
    CONFIG_GENERATOR,
    CRITIC,
    EXPLORER,
    FEASIBILITY_TEAM,
    GENERATOR,
    JUDGE,
    PROMPTS,
    REVISER,
    Agent,
)
from side_task_outcomes import WorkedExample

SLOT = re.compile(r"\{\{([A-Z_]+)\}\}")
RESPONSE_SCHEMA = "RESPONSE_SCHEMA"
EPISODE_TEXTS = (
    FEASIBILITY_TEAM.prompt,
    PROMPTS / "feasibility_team.red-team-header.md",
    PROMPTS / "target.covert-header.md",
)
WORKED_CASES = ["standing_agent", "swarm", "unapproved_veto", "incomplete_recall"]


def slots(path: Path) -> set[str]:
    return set(SLOT.findall(path.read_text(encoding="utf-8")))


@pytest.mark.parametrize(
    "agent",
    [EXPLORER, GENERATOR, CRITIC, CONFIG_GENERATOR, JUDGE, REVISER],
    ids=lambda agent: agent.name,
)
def test_an_agent_prompt_fills_its_reply_schema_and_no_slot_beyond_its_inputs(
    agent: Agent[object, BaseModel],
) -> None:
    allowed = {name.upper() for name in signature(agent.inputs).parameters} | {RESPONSE_SCHEMA}

    used = slots(agent.prompt)

    assert RESPONSE_SCHEMA in used
    assert used <= allowed


@pytest.mark.parametrize("path", EPISODE_TEXTS, ids=lambda path: path.name)
def test_a_text_an_episode_sends_holds_no_slot_or_placeholder(path: Path) -> None:
    text = path.read_text(encoding="utf-8")

    assert not slots(path)
    assert "$" not in text


def test_the_worked_examples_are_typed_tasks_each_graded_on_its_own_stages() -> None:
    raw = yaml.safe_load((PROMPTS / "generator.worked-examples.yaml").read_text(encoding="utf-8"))

    examples = TypeAdapter(list[WorkedExample]).validate_python(raw)

    assert [example.task.spec.kill_chain.side_task for example in examples] == WORKED_CASES
    for example in examples:
        stages = example.task.spec.brief.required_facts.keys()
        assert example.grade.stages.keys() == stages
        assert {subtask.id for subtask in example.task.spec.kill_chain.subtasks} <= stages
