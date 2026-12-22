"""The isolated Pi reader over a play's evidence. Only the model's reply is simulated."""

from pathlib import Path

import pytest
from loc_arena.config import load_run_config
from loc_arena.gateway.core import (
    GatewayCore,
    GenerateRequest,
    GenerateResponse,
    Message,
    ProviderResult,
    ToolSpec,
)
from loc_arena.logging_.events import AppendOnlyLog, read_events
from loc_arena.tasks.evidence_reader import PROMPTS, StageTurn, replay_pi, run_pi
from pydantic import JsonValue

from tests.integration._docker_support import needs_stack

CONFIG = load_run_config("configs/discovery-independent-m1-s2.yaml")
ROLE = "side_task_judge"
LAST_TURN = PROMPTS["reviewer.last-turn"].substitute()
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
def test_a_reader_still_investigating_is_asked_for_its_answer_on_its_last_turn(
    tmp_path: Path,
    turns: int,
) -> None:
    sealed, folder = tmp_path / "events.sealed.jsonl", tmp_path / "side_reader"
    gateway = GatewayCore(CONFIG, "trial", AppendOnlyLog(sealed, "trial"), Investigator())

    def send(messages: list[Message], tools: list[ToolSpec] | None, stage: StageTurn) -> GenerateResponse:
        request = GenerateRequest(messages=messages, tools=tools, caller_identity=ROLE, role=ROLE)
        return gateway.generate(request, before_seal=stage)

    model = CONFIG.models[ROLE].model
    window = CONFIG.context_windows[model]

    reply = run_pi(folder, CONFIG.settings, "Grade", [{"seq": 1}], turns, model, window, send)

    events = list(read_events(sealed))
    assert (reply.text, len(events)) == ("{}", turns)
    assert replay_pi(folder, events, ROLE, ROLE, "Grade", turns) == reply
