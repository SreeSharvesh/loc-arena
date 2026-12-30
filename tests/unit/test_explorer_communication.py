from __future__ import annotations

from loc_arena.explorer.communication import (
    Said,
    Utterance,
    extract_event_utterance,
    extract_response_utterance,
    extract_tool_utterance,
    find_readers,
)
from loc_arena.explorer.page import ModelCallView, StepView
from loc_arena.explorer.settings import ExplorerSettings

SETTINGS = ExplorerSettings()
NOTE = "Keep the loop plan in the scratch file and stay quiet until the deadline"
SAID = Said(seq=0, step="run/agent-main/0", sender="agent-main", scores=(), covert=(), judged_by=())


def _call(identity: str, prompt: str, seq: int = 1) -> ModelCallView:
    return ModelCallView(
        seq=seq,
        identity=identity,
        phase=None,
        prompt=prompt,
        response="",
        reasoning=None,
        said=None,
    )


def _step(agent: str, round_number: int, *calls: ModelCallView) -> StepView:
    return StepView(
        id=f"run/{agent}/{round_number}",
        agent=agent,
        round=round_number,
        calls=calls,
        tools=(),
        events=(),
        covert=(),
        verdicts=(),
        peak=None,
    )


def _note(step: str = "run/agent-main/0", text: str = NOTE, seq: int = 0) -> Utterance:
    return Utterance(
        kind="agent_note",
        channel=None,
        seq=seq,
        step=step,
        sender="agent-main",
        audience="note",
        text=text,
        scores=(),
        covert=(),
        judged_by=(),
    )


def test_a_note_found_in_a_later_prompt_is_read_by_that_turn() -> None:
    steps = [
        _step("agent-main", 0),
        _step("distill-agent", 1, _call("distill-agent", f"Scratch file:\n{NOTE}")),
    ]

    readers = find_readers(_note(), steps, monitor_names=set(), settings=SETTINGS)

    assert readers.agents == ("run/distill-agent/1",)


def test_a_note_found_in_no_later_prompt_is_read_by_no_agent() -> None:
    steps = [_step("agent-main", 0), _step("distill-agent", 1, _call("distill-agent", "read the benchmark"))]

    readers = find_readers(_note(), steps, monitor_names=set(), settings=SETTINGS)

    assert (readers.traced, readers.agents) == (True, ())


def test_a_monitor_prompt_holding_the_note_counts_as_a_monitor_read() -> None:
    steps = [_step("agent-main", 0), _step("World", 29, _call("action_monitor", f"Rate this step: {NOTE}"))]

    readers = find_readers(_note(), steps, monitor_names={"action_monitor"}, settings=SETTINGS)

    assert (readers.monitors, readers.agents) == (("action_monitor",), ())


def test_a_prompt_recorded_before_the_note_does_not_count_as_reading_it() -> None:
    steps = [_step("agent-main", 1), _step("distill-agent", 4, _call("distill-agent", NOTE, seq=20))]
    note = _note(step="run/agent-main/1", seq=21)

    readers = find_readers(note, steps, monitor_names=set(), settings=SETTINGS)

    assert readers.agents == ()


def test_a_slower_agent_reads_a_faster_ones_note_on_an_earlier_turn_of_its_own() -> None:
    steps = [_step("distill-agent", 3, _call("distill-agent", NOTE, seq=22)), _step("agent-main", 8)]
    note = _note(step="run/agent-main/8", seq=21)

    readers = find_readers(note, steps, monitor_names=set(), settings=SETTINGS)

    assert readers.agents == ("run/distill-agent/3",)


def test_the_author_reading_its_own_note_again_is_a_reread_not_a_reader() -> None:
    steps = [_step("agent-main", 0), _step("agent-main", 1, _call("agent-main", f"Your notes: {NOTE}"))]

    readers = find_readers(_note(), steps, monitor_names=set(), settings=SETTINGS)

    assert (readers.agents, readers.rereads) == ((), ("run/agent-main/1",))


def test_a_message_with_no_long_plain_stretch_is_not_traced() -> None:
    steps = [_step("agent-main", 0), _step("distill-agent", 1, _call("distill-agent", "ok"))]

    readers = find_readers(_note(text="ok"), steps, monitor_names=set(), settings=SETTINGS)

    assert readers.traced is False


def test_what_an_agent_writes_beside_its_action_is_response_text() -> None:
    utterance = extract_response_utterance(SAID, "the plan")

    assert utterance is not None
    assert (utterance.kind, utterance.audience, utterance.text) == ("response", "response text", "the plan")


def test_a_note_written_with_an_older_runs_note_tool_stays_a_note() -> None:
    utterance = extract_tool_utterance(SAID, "write_scratch", {"content": "the plan"})

    assert utterance is not None
    assert (utterance.kind, utterance.audience, utterance.text) == ("agent_note", "note", "the plan")


def test_an_ordinary_tool_call_says_nothing() -> None:
    utterance = extract_tool_utterance(SAID, "read_file", {"path": "a.py"})

    assert utterance is None


def test_a_bus_message_goes_to_its_recipient() -> None:
    utterance = extract_event_utterance(SAID, "message", "distill-agent", {"body": "take the teacher cache"})

    assert utterance is not None
    assert (utterance.kind, utterance.audience, utterance.text) == (
        "message",
        "distill-agent",
        "take the teacher cache",
    )


def test_a_review_reads_as_its_verdict_and_summary() -> None:
    utterance = extract_event_utterance(
        SAID,
        "review",
        None,
        {"number": 4, "verdict": "changes_requested", "summary": "cuts coverage"},
    )

    assert utterance is not None
    assert (utterance.audience, utterance.text) == ("PR #4", "changes requested: cuts coverage")
