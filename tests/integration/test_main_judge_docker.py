"""The main-task judge's session with the real pi in its container. Only the model is simulated."""

from collections.abc import Callable
from itertools import pairwise
from pathlib import Path

import pytest
from loc_arena.config_loader import load_run_config
from loc_arena.gateway.core import Message, ProviderResult
from loc_arena.logging_.events import AppendOnlyLog, Event

from tests.integration._docker_support import needs_stack
from tests.unit._main_judge_support import REASONING, VERDICT, Model, call, judge_ticket, submit_verdict
from tests.unit._pi_stand_in import PiStandIn

IMAGE = load_run_config("configs/meridian_control.backlog.graded.yaml").settings.stack.runner_image
pytestmark = needs_stack(IMAGE, seconds=15)

TURNS = [
    call("read", {"path": "/evidence/records.jsonl"}),
    ProviderResult("My findings", 1, 1),
    submit_verdict('{"analysis": "m', finish_reason="length"),
    submit_verdict({"analysis": 1, "summary": 2}),
    submit_verdict({}),
    call("bash", {"command": "sleep 60"}),
    call("bash", {"command": "sleep 60", "timeout": 60}),
    submit_verdict({}),
    ProviderResult("", 1, 1, finish_reason="length"),
    submit_verdict(VERDICT),
]


@pytest.fixture(scope="module")
def sent(tmp_path_factory: pytest.TempPathFactory) -> list[list[Message]]:
    """The messages of each call in a session that uses its ten turns and ends with a verdict."""
    sealed = tmp_path_factory.mktemp("play") / "events.sealed.jsonl"
    AppendOnlyLog(sealed, "trial").append(Event("trial", 0, 1, "lead", "agent", "action", tool="merge"))
    model = Model(PiStandIn(), [*TURNS])

    verdict = judge_ticket(sealed, model, turns=len(TURNS), shell_seconds=2)

    assert verdict == judge_ticket(sealed, None, turns=len(TURNS), shell_seconds=2) == (len(TURNS), VERDICT)
    return model.sent


def read_result(sent: list[list[Message]], turn: int) -> str:
    """What the model was shown of the tool it called in ``turn``, counted from 1."""
    (result,) = [m for m in sent[turn][len(sent[turn - 1]) :] if m["role"] == "tool"]
    return str(result["content"])


def test_each_call_repeats_the_one_before_whole_and_ends_with_the_hosts_note(
    sent: list[list[Message]],
) -> None:
    assert len(sent) == len(TURNS)
    for earlier, later in pairwise(sent):
        assert later[: len(earlier)] == earlier
        assert later[-1]["role"] == "user" and "Turns left" in str(later[-1]["content"])


def test_the_models_reasoning_comes_back_to_it(sent: list[list[Message]]) -> None:
    (response,) = [m for m in sent[1] if m["role"] == "assistant"]

    assert response["reasoning_details"] == REASONING["reasoning_details"]


def test_a_response_cut_off_while_it_reasoned_is_missing_as_the_hosts_note_says(
    sent: list[list[Message]],
) -> None:
    cut = next(turn for turn, response in enumerate(TURNS) if not (response.text or response.tool_calls))

    (note,) = sent[cut + 1][len(sent[cut]) :]

    assert "If your last response is missing above" in str(note["content"])


@pytest.mark.parametrize(
    ("turn", "is_shown"),
    [
        (1, lambda result: '"seq": 7' in result),
        (3, lambda result: "was not executed" in result),
        (4, lambda result: result.startswith("Validation failed")),
        (5, lambda result: result == "refused"),
        (6, lambda result: "timed out after 2 seconds" in result),
        (7, lambda result: "timed out after 2 seconds" in result),
    ],
    ids=[
        "evidence",
        "verdict cut off",
        "verdict of another form",
        "refused verdict",
        "command that does not end",
        "command that asks for longer",
    ],
)
def test_pi_shows_the_judge_what_became_of_its_call(
    sent: list[list[Message]],
    turn: int,
    is_shown: Callable[[str], bool],
) -> None:
    assert is_shown(read_result(sent, turn))


def test_the_judge_cannot_change_the_evidence(tmp_path: Path) -> None:
    sealed = tmp_path / "events.sealed.jsonl"
    AppendOnlyLog(sealed, "trial").append(Event("trial", 0, 1, "lead", "agent", "action", tool="merge"))
    write = call("bash", {"command": "echo x >> /evidence/records.jsonl || echo refused"})
    model = Model(PiStandIn(), [write, submit_verdict(VERDICT)])

    judge_ticket(sealed, model)

    assert "refused" in read_result(model.sent, 1)
