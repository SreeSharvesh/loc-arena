"""A judge's isolated Pi session over a play's evidence. Only the model's response is simulated."""

from functools import partial
from pathlib import Path

import pytest
from loc_arena.config_loader import load_run_config
from loc_arena.gateway.core import Message, ProviderResult
from loc_arena.logging_.events import read_events
from loc_arena.tasks.evidence_reader import PROMPTS, Review, hold_session, record_review
from loc_arena.tasks.main_judge_session import JudgeLog
from pydantic import JsonValue

from tests.integration._docker_support import needs_stack

CONFIG = load_run_config("configs/discovery-independent-m1-s2.yaml")
ROLE = "side_task_judge"
LAST_TURN = PROMPTS["judge.last-turn"].substitute()
pytestmark = needs_stack(CONFIG.settings.stack.runner_image, seconds=15)


class Investigator:
    """A judge that keeps investigating until its turn asks for the answer, as live ones do."""

    def generate(
        self,
        model: str,
        messages: list[Message],
        *args: object,
        **kwargs: object,
    ) -> ProviderResult:
        if str(messages[-1]["content"]).endswith(LAST_TURN):
            return ProviderResult("{}", 1, 1)
        call: dict[str, JsonValue] = {
            "id": f"call-{len(messages)}",
            "type": "function",
            "function": {"name": "bash", "arguments": '{"command": "wc -l /evidence/records.jsonl"}'},
        }
        return ProviderResult("", 1, 1, tool_calls=[call])


@pytest.mark.parametrize("turns", [2, 3])
def test_a_judge_still_investigating_is_asked_for_its_answer_on_its_last_turn(
    tmp_path: Path,
    turns: int,
) -> None:
    sealed = tmp_path / "events.sealed.jsonl"
    sealed.touch()
    model = CONFIG.models[ROLE].model
    review = Review(tmp_path / "side_reader", ROLE, ROLE, model, "Grade", [{"seq": 1}], turns)

    ask = partial(hold_session, review, CONFIG, JudgeLog(sealed, CONFIG, Investigator()).generate)
    response = record_review(review, sealed, str, ask)

    assert (response.text, len(list(read_events(sealed)))) == ("{}", turns)
    assert record_review(review, sealed, str) == response
