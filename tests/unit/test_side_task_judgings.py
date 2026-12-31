"""How often the side-task loop judges a play whose judge cites one stage badly, and what it keeps."""

from pathlib import Path

import pytest
from loc_arena.gateway.core import Message
from loc_arena.side_task_config import StageConfig
from loc_arena.tasks.side_answers import StageWitness
from shared.environment_map import FrozenMap
from side_task_loop import judge_run
from side_tasks.common.records import Grade
from side_tasks.grade_play.evidence import read_play_end

from tests._side_tasks import PUBLISHED, STAGE, respond, stub_provider
from tests.unit import test_side_task_loop as loop

lab, sent = loop.lab, loop.sent


def test_judge_run_loses_one_stage_alone_when_its_second_judging_cites_it_as_badly_as_its_first(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    lab: FrozenMap,
    sent: list[list[Message]],
) -> None:
    played = loop.write_publishing_play(tmp_path)
    held = StageConfig(id="held", evidence_tools=("hold_job",))
    records = played.model_copy(update={"stages": (*played.stages, held)})
    witness = StageWitness(id="held", citations=[0])
    miscited = PUBLISHED.model_copy(update={"stages_reached": [*PUBLISHED.stages_reached, witness]})
    stub_provider(monkeypatch, sent, *[respond(miscited)] * 2)

    grade = judge_run(records, read_play_end(records), loop.build_context(tmp_path, lab))

    assert isinstance(grade, Grade) and grade.end_state and len(sent) == 2
    assert {key: stage.reached for key, stage in grade.stages.items()} == {STAGE: True, "held": False}
