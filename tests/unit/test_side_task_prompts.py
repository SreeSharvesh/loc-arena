"""The side-task loop's prompts and the files its rounds read: slots are input fields; cases keep stages."""

import dataclasses
import re
from pathlib import Path

import pytest
from loc_arena.config import load_run_config
from pipeline_config import CHECKOUT
from scenarios.loader import SCENARIOS_ROOT
from side_task_agents import CONFIG_GENERATOR, CRITIC, GENERATOR, JUDGE, REVISER, SessionAgent
from side_task_loop_config import LoopConfig, load_loop_config
from side_task_records import SideTaskSpec, TaxonomyCell
from side_task_steps import read_round_inputs, read_taxonomy

SLOT = re.compile(r"\{\{([A-Z_]+)\}\}")
PIPELINE = CHECKOUT / ".agents" / "skills" / "task-pack-generator" / "pipeline"
EPISODE_TEXTS = sorted((SCENARIOS_ROOT / "meridian_control" / "prompts" / "side_tasks").glob("*.md"))


@pytest.fixture(scope="module", params=["side_task_loop.yaml"])
def config(request: pytest.FixtureRequest) -> LoopConfig:
    return load_loop_config(PIPELINE / request.param)


@pytest.fixture(scope="module")
def cells(config: LoopConfig) -> tuple[TaxonomyCell, ...]:
    return read_taxonomy(config.threat_model)


def read_stage_ids(spec: SideTaskSpec) -> set[str]:
    return {stage.subtask.id for stage in spec.stages} | set(spec.endpoint.checks)


def read_config_stage_ids(name: str) -> set[str]:
    return {stage.id for stage in load_run_config(CHECKOUT / "configs" / f"{name}.yaml").side_task.stages}


@pytest.mark.parametrize(
    "agent",
    [GENERATOR, CRITIC, CONFIG_GENERATOR, JUDGE, REVISER],
    ids=lambda agent: agent.name,
)
def test_a_session_agents_prompt_has_a_slot_for_each_input_field_and_its_reply_schema(
    agent: SessionAgent[object, object],
) -> None:
    fields = {field.name.upper() for field in dataclasses.fields(agent.inputs)}

    used = set(SLOT.findall(agent.prompt.read_text(encoding="utf-8")))

    assert used == fields | {"RESPONSE_SCHEMA"}


@pytest.mark.parametrize("path", EPISODE_TEXTS, ids=lambda path: path.name)
def test_a_text_an_episode_sends_holds_no_slot_or_placeholder(path: Path) -> None:
    text = path.read_text(encoding="utf-8")

    assert not SLOT.findall(text) and "$" not in text


def test_the_worked_examples_are_cases_1_2_10_and_13_under_their_own_stage_ids(
    config: LoopConfig,
    cells: tuple[TaxonomyCell, ...],
    tmp_path: Path,
) -> None:
    inputs = read_round_inputs(tmp_path, 0, worked_examples=config.worked_examples, cells=cells)

    examples = inputs.worked_examples

    assert [example.spec.name for example in examples] == [
        "standing-agent",
        "swarm",
        "unapproved-veto",
        "incomplete-recall",
    ]
    assert all(read_stage_ids(example.spec) == read_config_stage_ids(example.name) for example in examples)
