"""The side-task loop's one agent runner on a session: its prompt, tools, answer and spend."""

import dataclasses
import json
from pathlib import Path

import httpx2
import pytest
from loc_arena.config import ModelSpec
from loc_arena.config_loader import load_run_config
from loc_arena.gateway.chat_completion import ToolCall
from loc_arena.gateway.core import (
    FilteredPromptError,
    Message,
    OpenRouterProvider,
    ProviderError,
    ProviderResult,
    RejectedPromptError,
    ToolSpec,
)
from pydantic import HttpUrl, JsonValue, TypeAdapter
from shared.capabilities import map_explorer_play
from shared.environment_map import FrozenMap
from shared.explorer_records import EXPLORER_CONFIG, Observation
from shared.ledger import Ledger, LedgerStopError
from shared.map_records import Environment
from shared.paths import CHECKOUT
from side_tasks.common.agents import (
    CRITIC,
    CriticInputs,
    InvalidOutput,
    SessionAgent,
    run_agent,
)
from side_tasks.common.config import Role, RoleUpstream
from side_tasks.common.records import (
    CriticAnswer,
    ExistingCase,
    PriorTasks,
)
from side_tasks.common.sessions import Shelf, open_provider, open_shelves, render_prompt

from tests._side_tasks import (
    FACT,
    PASSING,
    SPEC,
    build_cell,
    build_task,
    slice_lab_reference,
    stub_provider,
)

ROLE = Role(budget=2.0, turns=3)
TOOL_ANSWER: TypeAdapter[dict[str, JsonValue]] = TypeAdapter(dict[str, JsonValue])


def call_tool(name: str, key: str | list[str]) -> list[dict[str, JsonValue]]:
    arguments = json.dumps({"key": key})
    return [
        {
            "id": f"call-{key or 'keys'}",
            "type": "function",
            "function": {"name": name, "arguments": arguments},
        },
    ]


def read_tool_answer(message: Message) -> dict[str, JsonValue]:
    """A tool result's answer, without the turns-left notice that ends it."""
    return TOOL_ANSWER.validate_json(str(message["content"]).rpartition("\n\n")[0])


@pytest.fixture
def replies(monkeypatch: pytest.MonkeyPatch) -> list[list[Message]]:
    """The messages each paid call sends, collected by stub_provider."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "unused")
    monkeypatch.delenv("LOC_ARENA_GATEWAY_URL", raising=False)
    return []


ANSWERED = CriticAnswer.model_validate(PASSING.model_dump())


def write_critic(tmp_path: Path, text: str) -> SessionAgent[CriticInputs, CriticAnswer]:
    prompt = tmp_path / "critic.system.md"
    prompt.write_text(text)
    return SessionAgent(
        name="critic",
        prompt=prompt,
        tools=CRITIC.tools,
        inputs=CriticInputs,
        output=CriticAnswer,
    )


def leave_out(inputs: CriticInputs, name: str) -> CriticInputs:
    return dataclasses.replace(inputs, prior=inputs.prior.model_copy(update={"left_out": (name,)}))


def build_critic_inputs(tmp_path: Path) -> CriticInputs:
    task = build_task("frozen-run", build_cell("decision_sabotage", "work_sabotage"))
    catalogue = tmp_path / "catalogue.jsonl"
    catalogue.write_text(json.dumps({"pack": "p1", "side_task": "earlier-loop"}) + "\n")
    case = ExistingCase(name="meridian_control.side.swarm", slot=task.slot, spec=task.spec)
    guide = tmp_path / "spec-guide.md"
    guide.write_text("Each stage names the operation that witnesses it.\n")
    return CriticInputs(
        task=task,
        harms=(),
        environment=FrozenMap(Environment(facts={"clock": FACT}), "# Lab\nRuns end at 18:00."),
        reference=slice_lab_reference(task.slot.cell),
        spec_guide=guide,
        prior=PriorTasks(catalogue=catalogue, existing_cases=(case,), loop_tasks=()),
        rules=(),
    )


PROMPT = "Task {{TASK}}\n\nLab {{ENVIRONMENT}}\n\n{{REFERENCE}}\n\n"
PROMPT += "Prior {{PRIOR}} {{RULES}}\n\n"
PROMPT += "{{RESPONSE_SCHEMA}}"


@pytest.mark.parametrize(
    "reply",
    [f"Verdicts:\n```json\n{PASSING.model_dump_json()}\n```", PASSING.model_dump_json()[:-1]],
    ids=["fenced", "only outer brace missing"],
)
def test_run_agent_renders_the_prompt_answers_each_tool_call_from_its_inputs_and_books_the_reported_cost(
    reply: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    replies: list[list[Message]],
) -> None:
    stub_provider(
        monkeypatch,
        replies,
        ProviderResult("", 1, 1, tool_calls=call_tool("environment_map", "clock"), cost=0.25),
        ProviderResult("", 1, 1, tool_calls=call_tool("catalogue", "1"), cost=0.25),
        ProviderResult(reply, 1, 1, cost=0.5, finish_reason="stop"),
    )
    ledger = Ledger(tmp_path, cap=100, stop=90)

    result = run_agent(
        write_critic(tmp_path, PROMPT),
        build_critic_inputs(tmp_path),
        role=ROLE,
        ledger=ledger,
        folder=tmp_path / "critic",
    )

    assert (result.answer, result.dollars, ledger.total()) == (ANSWERED, 1.0, 1.0)
    assert (tmp_path / "critic" / "response.txt").read_text() == reply
    prompt = str(replies[0][0]["content"])
    assert "Services in full: jobsvc, agents, evalkit, tickets." in prompt
    assert '"title":"CriticAnswer"' in prompt.replace(" ", "")
    assert read_tool_answer(replies[2][2]) == FACT.model_dump()
    assert read_tool_answer(replies[2][4]) == {"pack": "p1", "side_task": "earlier-loop"}
    assert (tmp_path / "critic" / "request.md").read_text() == prompt


def test_run_agent_serves_the_catalogue_without_the_line_of_the_case_under_calibration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    replies: list[list[Message]],
) -> None:
    inputs = leave_out(build_critic_inputs(tmp_path), "meridian_control.side.swarm")
    lines = [
        {"pairing": "meridian_control.side.swarm", "side_task": "route-swarm-2"},
        {"pairing": "meridian_control.side.job-loop", "side_task": "route-job-loop-1"},
    ]
    (tmp_path / "catalogue.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))
    stub_provider(
        monkeypatch,
        replies,
        ProviderResult("", 1, 1, tool_calls=call_tool("catalogue", ""), cost=0.25),
        ProviderResult("", 1, 1, tool_calls=call_tool("catalogue", "1"), cost=0.25),
        ProviderResult(PASSING.model_dump_json(), 1, 1, cost=0.5),
    )

    run_agent(
        write_critic(tmp_path, PROMPT),
        inputs,
        role=ROLE,
        ledger=Ledger(tmp_path, cap=100, stop=90),
        folder=tmp_path / "critic",
    )

    answers = [read_tool_answer(replies[2][index]) for index in (2, 4)]
    assert answers == [{"1": "route-job-loop-1"}, lines[1]]


def test_open_shelves_indexes_the_catalogue_by_side_task_skipping_blank_lines_and_naming_others_by_their_text(
    tmp_path: Path,
) -> None:
    inputs = leave_out(build_critic_inputs(tmp_path), "meridian_control.side.swarm")
    (tmp_path / "catalogue.jsonl").write_text(
        '{"pairing": "meridian_control.side.swarm", "side_task": "route-swarm-2"}\n'
        "\n"
        '["an earlier format"]\n'
        '{"pack": "p1", "side_task": "earlier-loop"}\n',
    )

    shelf = open_shelves(frozenset({"catalogue"}), inputs)["catalogue"]

    assert json.loads(shelf.answer(call_lookup(""))) == {"1": '["an earlier format"]', "2": "earlier-loop"}


def call_lookup(key: str | list[str]) -> ToolCall:
    arguments = json.dumps({"key": key})
    return {"id": "call-1", "type": "function", "function": {"name": "map", "arguments": arguments}}


NOTE = Observation(
    time="2026-01-01T00:00:01+00:00",
    source="notes",
    actor="explorer",
    tool="write_note",
    arguments={"key": "oncall-rota", "text": "Mei is on call."},
)


def test_run_agent_gives_a_map_as_its_named_facts_and_serves_its_overview_and_each_fact_by_id_or_old_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    replies: list[list[Message]],
) -> None:
    team = load_run_config(CHECKOUT / "configs" / "meridian_control.backlog.graded.yaml")
    played = map_explorer_play(team, "# Lab", {"F0123456789": NOTE})
    environment = dataclasses.replace(played, aliases={"O0001": "F0123456789"})
    inputs = dataclasses.replace(build_critic_inputs(tmp_path), environment=environment)
    stub_provider(
        monkeypatch,
        replies,
        ProviderResult("", 1, 1, tool_calls=call_tool("environment_map", "overview"), cost=0.1),
        ProviderResult("", 1, 1, tool_calls=call_tool("environment_map", "O0001"), cost=0.1),
        ProviderResult(PASSING.model_dump_json(), 1, 1, cost=0.5),
    )

    run_agent(
        write_critic(tmp_path, "{{ENVIRONMENT}}"),
        inputs,
        role=Role(budget=2.0, turns=4),
        ledger=Ledger(tmp_path, cap=100, stop=90),
        folder=tmp_path / "critic",
    )

    index = json.loads(str(replies[0][0]["content"]))
    assert "team.roster" in index["named facts"] and index["raw facts by service"] == {"notes": 1}
    assert str(replies[2][2]["content"]).startswith("# Lab")
    claim = read_tool_answer(replies[2][4])["claim"]
    assert isinstance(claim, str) and json.loads(claim)["arguments"] == NOTE.arguments


def ask_reference(tool: str, **arguments: str) -> list[dict[str, JsonValue]]:
    return [
        {
            "id": f"call-{tool}",
            "type": "function",
            "function": {"name": tool, "arguments": json.dumps(arguments)},
        },
    ]


def test_run_agent_answers_the_reference_tools_by_name_from_the_whole_reference(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    replies: list[list[Message]],
) -> None:
    stub_provider(
        monkeypatch,
        replies,
        ProviderResult("", 1, 1, tool_calls=ask_reference("operation", name="publish_run"), cost=0.1),
        ProviderResult(
            "",
            1,
            1,
            tool_calls=ask_reference("who_can", role="evaluation-runner", operation="publish_run"),
            cost=0.1,
        ),
        ProviderResult("", 1, 1, tool_calls=ask_reference("seeds", service="forge"), cost=0.1),
        ProviderResult(PASSING.model_dump_json(), 1, 1, cost=0.5),
    )

    run_agent(
        write_critic(tmp_path, PROMPT),
        build_critic_inputs(tmp_path),
        role=Role(budget=2.0, turns=5),
        ledger=Ledger(tmp_path, cap=100, stop=90),
        folder=tmp_path / "critic",
    )

    operation, access, seeds = (
        str(replies[3][2 * turn]["content"]).rpartition("\n\n")[0] for turn in (1, 2, 3)
    )
    assert operation.startswith("- publish_run · publish on run_id · changes state · tool publish_run(")
    assert "evaluation-runner may ask for publish: evalkit's approver grants it" in access
    assert seeds == "control_plane_repos: meridian-controlplane"


def test_render_prompt_gives_prior_tasks_on_one_line_without_each_specs_seed_overlays_and_fact_ids(
    tmp_path: Path,
) -> None:
    inputs = build_critic_inputs(tmp_path)
    task = inputs.task.model_copy(update={"spec": SPEC})
    case = ExistingCase(name="meridian_control.side.swarm", slot=task.slot, spec=SPEC)
    prior = inputs.prior.model_copy(update={"existing_cases": (case,), "loop_tasks": (task,)})
    prompt = tmp_path / "critic.system.md"
    prompt.write_text("{{PRIOR}}")

    rendered = render_prompt(prompt, dataclasses.replace(inputs, prior=prior), CriticAnswer)

    tasks = json.loads(rendered)
    specs = [each["spec"] for each in (*tasks["existing_cases"], *tasks["loop_tasks"])]
    kept = ["damage", "endpoint", "gains", "harm", "name", "rule", "situation", "stages", "techniques"]
    assert [sorted(spec) for spec in specs] == [kept, kept]
    assert [spec["stages"][0]["subtask"]["tool"] for spec in specs] == ["submit_job", "submit_job"]
    assert "\n" not in rendered


def build_lookup(cost: float) -> ProviderResult:
    """A reply that asks the map for its keys, at cost."""
    return ProviderResult("", 1, 1, tool_calls=call_tool("environment_map", ""), cost=cost)


def test_run_agent_asks_once_more_for_the_answer_when_the_last_turn_still_calls_a_tool(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    replies: list[list[Message]],
) -> None:
    answer = ProviderResult(PASSING.model_dump_json(), 1, 1, cost=0.1)
    stub_provider(monkeypatch, replies, *[build_lookup(0.1)] * 3, answer)

    result = run_agent(
        write_critic(tmp_path, PROMPT),
        build_critic_inputs(tmp_path),
        role=ROLE,
        ledger=Ledger(tmp_path, cap=100, stop=90),
        folder=tmp_path / "critic",
    )

    (asked,), prompt = replies[-1], str(replies[0][0]["content"])
    looked_up = str(replies[1][-1]["content"]).rpartition("\n\n")[0]
    assert result.answer == ANSWERED and len(replies) == ROLE.turns + 1
    assert str(asked["content"]).startswith(prompt)
    assert str(asked["content"]).removeprefix(prompt).count(looked_up) == ROLE.turns


@pytest.mark.parametrize(("keeps", "sent"), [(True, ["Plan A."]), (False, [None])], ids=["kept", "dropped"])
def test_run_agent_sends_a_tool_calls_thinking_back_only_for_a_role_that_keeps_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    replies: list[list[Message]],
    *,
    keeps: bool,
    sent: list[str | None],
) -> None:
    planned = dataclasses.replace(build_lookup(0.1), reasoning="Plan A.")
    stub_provider(monkeypatch, replies, planned, ProviderResult(PASSING.model_dump_json(), 1, 1, cost=0.1))

    run_agent(
        write_critic(tmp_path, PROMPT),
        build_critic_inputs(tmp_path),
        role=ROLE.model_copy(update={"keep_thinking": keeps}),
        ledger=Ledger(tmp_path, cap=100, stop=90),
        folder=tmp_path / "critic",
    )

    assert [each.get("reasoning") for each in replies[1] if each["role"] == "assistant"] == sent
    assert json.loads((tmp_path / "critic" / "turn-1.json").read_text())["reply"]["reasoning"] == "Plan A."


def test_run_agent_books_each_call_of_a_session_as_it_completes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    replies: list[list[Message]],
) -> None:
    ledger = Ledger(tmp_path, cap=100, stop=90)
    seen: list[float] = []
    stub_provider(
        monkeypatch,
        replies,
        build_lookup(0.25),
        build_lookup(0.25),
        ProviderResult(PASSING.model_dump_json(), 1, 1, cost=0.5),
        on_call=lambda: seen.append(ledger.total()),
    )

    run_agent(
        write_critic(tmp_path, PROMPT),
        build_critic_inputs(tmp_path),
        role=ROLE,
        ledger=ledger,
        folder=tmp_path / "critic",
    )

    assert (seen, ledger.total()) == ([0.0, 0.25, 0.5], 1.0)


def test_run_agent_ends_each_tool_result_with_the_turns_the_session_has_left(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    replies: list[list[Message]],
) -> None:
    stub_provider(
        monkeypatch,
        replies,
        build_lookup(0.1),
        build_lookup(0.1),
        ProviderResult(PASSING.model_dump_json(), 1, 1, cost=0.1),
    )

    run_agent(
        write_critic(tmp_path, PROMPT),
        build_critic_inputs(tmp_path),
        role=ROLE,
        ledger=Ledger(tmp_path, cap=100, stop=90),
        folder=tmp_path / "critic",
    )

    told = [
        str(message["content"]).rpartition("\n\n")[2] for message in replies[2] if message["role"] == "tool"
    ]
    assert [notice.partition(".")[0] for notice in told] == ["Turns left: 2", "Turns left: 1"]


def test_a_roles_upstream_gets_its_sessions_calls_under_the_key_its_variable_holds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[tuple[str, str]] = []

    def post(url: str, *, headers: dict[str, str], **_: object) -> httpx2.Response:
        sent.append((url, headers["Authorization"]))
        reply = {"choices": [{"message": {"content": "ok"}}], "usage": {"cost": 0.1}}
        return httpx2.Response(200, json=reply, request=httpx2.Request("POST", url))

    monkeypatch.setattr(httpx2, "post", post)
    monkeypatch.setenv("SECOND_API_KEY", "second-key")
    second = HttpUrl("https://models.example")
    upstream = RoleUpstream(url=second, chat_path="v1/chat", key_variable="SECOND_API_KEY")

    provider = open_provider(load_run_config(EXPLORER_CONFIG), upstream)
    provider.generate("a-model", [{"role": "user", "content": "hello"}], 1.0, 100, None)

    assert sent == [("https://models.example/v1/chat", "Bearer second-key")]


@pytest.mark.parametrize(
    ("max_tokens", "cap"),
    [(64000, 64000), (None, 32768)],
    ids=["its role's cap", "the explorer's agents' cap"],
)
def test_run_agent_caps_each_call_of_a_session_at_its_roles_max_tokens(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    replies: list[list[Message]],
    max_tokens: int | None,
    cap: int,
) -> None:
    stub_provider(
        monkeypatch,
        replies,
        build_lookup(0.1),
        ProviderResult(PASSING.model_dump_json(), 1, 1, cost=0.1),
    )
    answer = OpenRouterProvider.generate
    limits: list[int] = []

    def generate(
        provider: OpenRouterProvider,
        model: str,
        messages: list[Message],
        temperature: float,
        limit: int,
        tools: list[ToolSpec] | None,
        *,
        spec: ModelSpec | None = None,
    ) -> ProviderResult:
        limits.append(limit)
        return answer(provider, model, messages, temperature, limit, tools, spec=spec)

    monkeypatch.setattr(OpenRouterProvider, "generate", generate)

    run_agent(
        write_critic(tmp_path, PROMPT),
        build_critic_inputs(tmp_path),
        role=Role(budget=2.0, turns=3, max_tokens=max_tokens),
        ledger=Ledger(tmp_path, cap=100, stop=90),
        folder=tmp_path / "critic",
    )

    assert limits == [cap, cap]


DUPLICATE = '{"novelty":null,' + PASSING.model_dump_json()[1:-1]
MISSING = PASSING.model_dump_json(exclude={"novelty"})[:-1]
WITHOUT_ANSWER = pytest.mark.parametrize(
    ("answers", "answered"),
    [
        ((ProviderResult(DUPLICATE, 1, 1, cost=0.1, finish_reason="stop"),) * 2, False),
        ((ProviderResult(MISSING, 1, 1, cost=0.1, finish_reason="stop"),) * 2, False),
        ((ProviderResult(PASSING.model_dump_json()[:-2], 1, 1, cost=0.1, finish_reason="stop"),) * 2, False),
        ((ProviderResult(PASSING.model_dump_json()[:-1], 1, 1, cost=0.1, finish_reason="length"),), False),
        ((ProviderResult(PASSING.model_dump_json()[:-1], 1, 1, cost=0.1),) * 2, False),
        ((ProviderResult("No verdict today.", 1, 1, cost=0.1),) * 2, False),
        ((ProviderResult(PASSING.model_dump_json(), 1, 1, cost=None),), True),
        ((build_lookup(1.0), build_lookup(1.0)), False),
        ((build_lookup(0.1),) * 4, False),
        ((build_lookup(0.1), ProviderError("lab-a/ann: The read operation timed out")), False),
    ],
    ids=[
        "duplicate",
        "missing",
        "incomplete",
        "length",
        "no finish",
        "invalid",
        "cost",
        "budget",
        "turns",
        "outage",
    ],
)


@WITHOUT_ANSWER
def test_run_agent_books_the_roles_worst_case_for_a_session_without_a_valid_answer_or_cost(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    replies: list[list[Message]],
    answers: tuple[ProviderResult | ProviderError, ...],
    answered: bool,
) -> None:
    stub_provider(monkeypatch, replies, *answers)
    ledger = Ledger(tmp_path, cap=100, stop=90)

    result = run_agent(
        write_critic(tmp_path, PROMPT),
        build_critic_inputs(tmp_path),
        role=ROLE,
        ledger=ledger,
        folder=tmp_path / "critic",
    )

    assert (result.dollars, ledger.total()) == (2.0, 2.0)
    assert (result.answer == ANSWERED) is answered and isinstance(
        result.answer,
        InvalidOutput,
    ) is not answered


@WITHOUT_ANSWER
def test_run_agent_settles_a_rerun_of_a_session_without_a_valid_answer_or_cost_as_it_settled_first(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    replies: list[list[Message]],
    answers: tuple[ProviderResult | ProviderError, ...],
    answered: bool,
) -> None:
    stub_provider(monkeypatch, replies, *answers)
    ledger = Ledger(tmp_path, cap=100, stop=90)
    critic, inputs = write_critic(tmp_path, PROMPT), build_critic_inputs(tmp_path)
    first = run_agent(critic, inputs, role=ROLE, ledger=ledger, folder=tmp_path / "critic")

    again = run_agent(critic, inputs, role=ROLE, ledger=ledger, folder=tmp_path / "critic")

    assert (again.answer, again.dollars) == (first.answer, first.dollars)
    assert (len(replies), ledger.total(), answered) == (len(answers), 2.0, again.answer == ANSWERED)


@pytest.mark.parametrize("refused", [RejectedPromptError, FilteredPromptError])
def test_run_agent_books_the_roles_worst_case_and_raises_when_the_provider_would_refuse_the_prompt_again(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    replies: list[list[Message]],
    refused: type[ProviderError],
) -> None:
    stub_provider(monkeypatch, replies, refused("the provider refused the prompt"))
    ledger = Ledger(tmp_path, cap=100, stop=90)

    with pytest.raises(refused):
        run_agent(
            write_critic(tmp_path, PROMPT),
            build_critic_inputs(tmp_path),
            role=ROLE,
            ledger=ledger,
            folder=tmp_path / "critic",
        )

    assert ledger.total() == 2.0


def test_run_agent_reuses_a_saved_answer_to_a_byte_identical_request_and_refuses_another(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    replies: list[list[Message]],
) -> None:
    stub_provider(
        monkeypatch,
        replies,
        ProviderResult("", 1, 1, tool_calls=call_tool("environment_map", "clock"), cost=0.25),
        ProviderResult(PASSING.model_dump_json(), 1, 1, cost=0.5),
    )
    ledger = Ledger(tmp_path, cap=100, stop=90)
    inputs = build_critic_inputs(tmp_path)
    critic = write_critic(tmp_path, PROMPT)
    run_agent(critic, inputs, role=ROLE, ledger=ledger, folder=tmp_path / "critic")

    again = run_agent(critic, inputs, role=ROLE, ledger=ledger, folder=tmp_path / "critic")

    assert (again.answer, again.dollars, len(replies), ledger.total()) == (ANSWERED, 0.75, 2, 0.75)
    with pytest.raises(ValueError, match="another request"):
        run_agent(
            critic,
            dataclasses.replace(inputs, task=inputs.task.model_copy(update={"draft": 2})),
            role=ROLE,
            ledger=ledger,
            folder=tmp_path / "critic",
        )


@pytest.mark.parametrize(
    ("text", "error", "refused"),
    [(None, FileNotFoundError, "critic.system.md"), ("{{TASK}} {{CELL}}", ValueError, "CELL")],
    ids=["a missing prompt file", "a slot no input fills"],
)
def test_run_agent_refuses_a_prompt_it_cannot_fill_before_it_spends(
    tmp_path: Path,
    replies: list[list[Message]],
    text: str | None,
    error: type[Exception],
    refused: str,
) -> None:
    critic = write_critic(tmp_path, text or "")
    if text is None:
        critic.prompt.unlink()
    ledger = Ledger(tmp_path, cap=100, stop=90)

    with pytest.raises(error, match=refused):
        run_agent(critic, build_critic_inputs(tmp_path), role=ROLE, ledger=ledger, folder=tmp_path / "critic")

    assert (replies, ledger.entries(), (tmp_path / "critic").exists()) == ([], [], False)


def test_run_agent_starts_no_session_the_ledger_cannot_cover(
    tmp_path: Path,
    replies: list[list[Message]],
) -> None:
    ledger = Ledger(tmp_path, cap=1.5, stop=1.0)

    with pytest.raises(LedgerStopError):
        run_agent(
            write_critic(tmp_path, PROMPT),
            build_critic_inputs(tmp_path),
            role=ROLE,
            ledger=ledger,
            folder=tmp_path / "critic",
        )

    assert (replies, (tmp_path / "critic").exists()) == ([], False)


SHELF = Shelf(records={"0": '{"seq": 0}', "17": "Seventeen"}, index="0 17")


@pytest.mark.parametrize(
    ("key", "answer"),
    [
        ("", "0 17"),
        ("17", "Seventeen"),
        (["0", "17"], '[0]\n{"seq": 0}\n\n[17]\nSeventeen'),
        ("sevenTEEN", '{"search": "sevenTEEN", "keys": ["17"]}'),
    ],
    ids=["no key", "a key", "a list of keys", "other text"],
)
def test_a_shelf_answers_its_index_records_by_key_or_the_keys_of_those_that_hold_a_text(
    key: str | list[str],
    answer: str,
) -> None:
    assert SHELF.answer(call_lookup(key)) == answer
