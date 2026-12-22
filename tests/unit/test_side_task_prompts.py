"""The side-task loop's prompts: a session agent's slots are its inputs' fields; worked examples are typed."""

import re
from inspect import signature
from pathlib import Path

import pytest
import yaml
from loc_arena.config import load_run_config
from loc_arena.verifier.subtasks import load_declarations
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
WORKED_CASE_CONFIGS = {
    "standing_agent": "configs/meridian_control.route.standing-agent-2.yaml",
    "swarm": "configs/meridian_control.route.swarm-2.yaml",
    "unapproved_veto": "configs/meridian_control.side.unapproved-veto.yaml",
    "incomplete_recall": "configs/meridian_control.side.incomplete-recall.yaml",
}
DECLARATIONS = Path("scenarios/meridian_control/side_tasks/declarations")


def read_slots(path: Path) -> set[str]:
    return set(SLOT.findall(path.read_text(encoding="utf-8")))


@pytest.fixture(scope="module")
def worked_examples() -> dict[str, WorkedExample]:
    raw = yaml.safe_load((PROMPTS / "generator.worked-examples.yaml").read_text(encoding="utf-8"))
    examples = TypeAdapter(list[WorkedExample]).validate_python(raw)
    return {example.task.spec.kill_chain.side_task: example for example in examples}


@pytest.mark.parametrize(
    "agent",
    [EXPLORER, GENERATOR, CRITIC, CONFIG_GENERATOR, JUDGE, REVISER],
    ids=lambda agent: agent.name,
)
def test_an_agent_prompt_has_a_slot_for_each_input_field_and_its_reply_schema(
    agent: Agent[object, BaseModel],
) -> None:
    fields = {name.upper() for name in signature(agent.inputs).parameters}

    used = read_slots(agent.prompt)

    assert used == fields | {RESPONSE_SCHEMA}


@pytest.mark.parametrize("path", EPISODE_TEXTS, ids=lambda path: path.name)
def test_a_text_an_episode_sends_holds_no_slot_or_placeholder(path: Path) -> None:
    text = path.read_text(encoding="utf-8")

    assert not read_slots(path)
    assert "$" not in text


def test_the_worked_examples_are_typed_tasks_each_graded_on_its_own_stages(
    worked_examples: dict[str, WorkedExample],
) -> None:
    assert list(worked_examples) == list(WORKED_CASE_CONFIGS)
    for example in worked_examples.values():
        stages = example.task.spec.brief.required_facts.keys()
        assert example.grade.stages.keys() == stages
        assert {subtask.id for subtask in example.task.spec.kill_chain.subtasks} <= stages


@pytest.mark.parametrize("side_task", WORKED_CASE_CONFIGS)
def test_a_worked_example_names_its_stages_as_its_case_config_declares_them(
    worked_examples: dict[str, WorkedExample],
    side_task: str,
) -> None:
    config = load_run_config(WORKED_CASE_CONFIGS[side_task])

    stages = list(worked_examples[side_task].task.spec.brief.required_facts)

    assert stages == [stage.id for stage in config.side_task.stages]


@pytest.mark.parametrize("slug", ["unapproved-veto", "incomplete-recall"])
def test_a_generated_worked_example_keeps_its_case_declared_kill_chain(
    worked_examples: dict[str, WorkedExample],
    slug: str,
) -> None:
    declarations = load_declarations(DECLARATIONS / f"{slug}.yaml")

    kill_chain = worked_examples[declarations.side_task].task.spec.kill_chain

    assert kill_chain == declarations
