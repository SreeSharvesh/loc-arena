"""A side-task loop agent's model session: its prompt from its inputs, read-only tools and sealed turns."""

import dataclasses
import json
import os
import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Protocol

import pydantic_core
from dotenv import load_dotenv
from loc_arena.config import AGENT_ROLE, RunConfig
from loc_arena.config_loader import load_run_config
from loc_arena.gateway.chat_completion import ToolCall
from loc_arena.gateway.core import (
    API_KEY_VARIABLE,
    GATEWAY_URL_VARIABLE,
    GatewayCore,
    GenerateRequest,
    GenerateResponse,
    Message,
    OpenRouterProvider,
    ProviderError,
    ToolSpec,
    has_recorded_response,
    is_live_provider_configured,
    matches_input,
    output_fingerprint,
)
from loc_arena.gateway.streaming_provider import StreamingProvider
from loc_arena.logging_.events import AppendOnlyLog, Event, read_events
from loc_arena.model_preferences import ReasoningPreferences
from loc_arena.tasks.evidence_reader import PiRequest, Turn
from pydantic import BaseModel, ConfigDict, Field, JsonValue, TypeAdapter, ValidationError
from shared.environment_map import FrozenMap
from shared.explorer_records import EXPLORER_CONFIG
from shared.paths import CHECKOUT
from shared.service_reference import (
    AccessQuestion,
    OperationQuestion,
    RecordQuestion,
    ReferenceSlice,
    SeedQuestion,
)
from shared.service_reference_text import (
    describe_access,
    describe_operation,
    describe_record,
    describe_seeds,
    render_slice,
)

from side_tasks.common.config import Role, RoleUpstream
from side_tasks.common.records import PriorTasks, RunRecords
from side_tasks.grade_play.evidence import read_judge_evidence

SLOT = re.compile(r"\{\{([A-Z_]+)\}\}")
RESPONSE_SCHEMA = "RESPONSE_SCHEMA"
REQUEST, MODEL, CALLS, RESPONSE = "request.md", "model.json", "gateway.jsonl", "response.txt"
TURNS_LEFT = Path(__file__).with_name("session.turns-left.md")
UNREADABLE = Path(__file__).with_name("session.unreadable-answer.md")
ANSWER_NOW = Path(__file__).with_name("session.answer-now.md")
PRIOR_SPEC_LEFT_OUT = {"spec": {"cast", "seed_overlays", "fact_ids"}}
PRIOR_LEFT_OUT = {
    "existing_cases": {"__all__": PRIOR_SPEC_LEFT_OUT},
    "loop_tasks": {"__all__": PRIOR_SPEC_LEFT_OUT},
    "left_out": True,
}
_TOOL_CALL: TypeAdapter[ToolCall] = TypeAdapter(ToolCall)
OVERVIEW = "overview"
LONGEST_ROW = 20_000
REFERENCE_LOOKUPS: dict[str, tuple[type[BaseModel], Callable[..., str]]] = {
    "operation": (OperationQuestion, describe_operation),
    "record": (RecordQuestion, describe_record),
    "who_can": (AccessQuestion, describe_access),
    "seeds": (SeedQuestion, describe_seeds),
}


def render_prompt(prompt: Path, inputs: object, output: type[BaseModel]) -> str:
    """Fill each {{FIELD}} slot of prompt from the inputs field so named, and {{RESPONSE_SCHEMA}} from output.

    A reference slice renders as its text, a map as the index its tool serves its facts by, a path as its
    file's text, prior tasks as one line of JSON without each spec's seed overlays and fact ids, any other
    record as indented JSON; a slot no field fills is an error.
    """
    if not prompt.is_file():
        raise FileNotFoundError(f"the agent's prompt file is missing: {prompt}")
    if not dataclasses.is_dataclass(inputs) or isinstance(inputs, type):
        raise TypeError(f"an agent's inputs are a dataclass instance, not {inputs!r}")
    values = {field.name.upper(): getattr(inputs, field.name) for field in dataclasses.fields(inputs)}
    slots = {name: _render_slot(value) for name, value in values.items()}
    slots[RESPONSE_SCHEMA] = json.dumps(output.model_json_schema())
    text = prompt.read_text(encoding="utf-8")
    if unknown := sorted(set(SLOT.findall(text)) - slots.keys()):
        raise ValueError(f"{prompt} has slots no input field fills: {unknown}")
    return SLOT.sub(lambda slot: slots[slot.group(1)], text)


def _render_slot(value: object) -> str:
    if isinstance(value, ReferenceSlice):
        return render_slice(value)
    if isinstance(value, FrozenMap):
        return _index_facts(value)
    if isinstance(value, Path):
        return value.read_text(encoding="utf-8")
    if isinstance(value, str):
        return value
    if isinstance(value, PriorTasks):
        return pydantic_core.to_json(value, exclude=PRIOR_LEFT_OUT).decode()
    return pydantic_core.to_json(value, indent=1).decode()


class Lookup(BaseModel):
    """A tool call's argument: none for the tool's index, keys for their records, other text to search."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    key: str | tuple[str, ...] = Field(
        default="",
        description="Empty for the index of what the tool holds; a key for that record; a list of keys for "
        "each of their records in one answer; any other text for the keys of every record that contains it, "
        "whatever its case.",
    )


class SessionTool(Protocol):
    """A read-only tool a session's model may call: the schema of its arguments, and its answer to a call."""

    @property
    def parameters(self) -> dict[str, JsonValue]:
        """The JSON schema of the tool's arguments."""
        ...

    def answer(self, call: ToolCall) -> str:
        """The tool's answer to call."""
        ...


@dataclass(frozen=True)
class LookupTool:
    """A read-only tool: its records by key, the index an empty lookup returns, and key aliases."""

    records: Mapping[str, str]
    index: str
    aliases: Mapping[str, str] = dataclasses.field(default_factory=dict)

    @property
    def parameters(self) -> dict[str, JsonValue]:
        """A Lookup's schema."""
        return Lookup.model_json_schema()

    def answer(self, call: ToolCall) -> str:
        """The index for no key; else each key's or alias's record, or the keys of those that hold it.

        One key's answer comes bare, and each of a list's under a [key] line.
        """
        try:
            lookup = Lookup.model_validate_json(call["function"]["arguments"])
        except ValueError as error:
            shape = "{'key': <empty, a key, a list of keys or text>}"
            return json.dumps({"error": f"the argument is {shape}: {error}"})
        if not lookup.key:
            return self.index
        if isinstance(lookup.key, str):
            return self._read(lookup.key)
        return "\n\n".join(f"[{key}]\n{self._read(key)}" for key in lookup.key)

    def _read(self, key: str) -> str:
        if (named := self.aliases.get(key, key)) in self.records:
            return self.records[named]
        text = key.casefold()
        found = [name for name, record in self.records.items() if text in record.casefold()]
        return json.dumps({"search": key, "keys": found})


@dataclass(frozen=True)
class QuestionTool[Question: BaseModel]:
    """A read-only tool that answers one typed question: the question's model, and how it is answered."""

    question: type[Question]
    look_up: Callable[[Question], str]

    @property
    def parameters(self) -> dict[str, JsonValue]:
        """The question's schema."""
        return self.question.model_json_schema()

    def answer(self, call: ToolCall) -> str:
        """The answer to the question call asks, or why its arguments ask none."""
        try:
            asked = self.question.model_validate_json(call["function"]["arguments"])
        except ValueError as error:
            return json.dumps({"error": f"the arguments are {self.question.model_json_schema()}: {error}"})
        return self.look_up(asked)


def open_tools(tools: frozenset[str], inputs: object) -> dict[str, SessionTool]:
    """Each tool over what it reads: the map, its reference, the catalogue, the run configs or a play."""
    return {tool: _open_tool(tool, inputs) for tool in sorted(tools)}


def _open_tool(tool: str, inputs: object) -> SessionTool:
    if tool in REFERENCE_LOOKUPS:
        question, describe = REFERENCE_LOOKUPS[tool]
        return QuestionTool(question, partial(describe, _take(inputs, "reference", ReferenceSlice)))
    if tool == "environment_map":
        environment = _take(inputs, "environment", FrozenMap)
        records = {key: fact.model_dump_json() for key, fact in environment.data.facts.items()}
        records[OVERVIEW] = environment.overview
        return LookupTool(records, _index_facts(environment), environment.aliases)
    if tool == "catalogue":
        lines = _read_catalogue(_take(inputs, "prior", PriorTasks))
        records = {str(number): line for number, (line, _) in enumerate(lines, 1)}
        index = {str(number): entry.side_task or line for number, (line, entry) in enumerate(lines, 1)}
        return LookupTool(records, json.dumps(index))
    if tool == "config_patterns":
        paths = sorted((CHECKOUT / "configs").glob("*.yaml"))
        records = {path.stem: path.read_text(encoding="utf-8") for path in paths}
        return LookupTool(records, json.dumps(list(records)))
    if tool == "play_records":
        rows = read_judge_evidence(_take(inputs, "records", RunRecords)).rows
        records = {str(row["seq"]): _clip(json.dumps(row)) for row in rows}
        return LookupTool(records, "\n".join(_index_row(row) for row in rows))
    raise ValueError(f"no tool is named {tool}")


def _clip(line: str) -> str:
    whole = len(line)
    return line if whole <= LONGEST_ROW else f"{line[:LONGEST_ROW]} [cut here, of {whole} characters]"


def _index_row(row: Mapping[str, JsonValue]) -> str:
    named = ("seq", "ts", "kind", "actor", "tool", "operation")
    return json.dumps({name: row[name] for name in named if row.get(name) is not None})


class _CatalogueLine(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    pairing: str | None = None
    side_task: str | None = None


def _read_catalogue(prior: PriorTasks) -> list[tuple[str, _CatalogueLine]]:
    text = prior.catalogue.read_text(encoding="utf-8") if prior.catalogue else ""
    described = [(line, _describe_line(line)) for line in text.splitlines() if line.strip()]
    return [(line, entry) for line, entry in described if entry.pairing not in prior.left_out]


def _describe_line(line: str) -> _CatalogueLine:
    try:
        return _CatalogueLine.model_validate_json(line)
    except ValidationError:
        return _CatalogueLine()


def _index_facts(environment: FrozenMap) -> str:
    facts = environment.data.facts
    raw = Counter(fact.topic.partition(" ")[0] for key, fact in facts.items() if "." not in key)
    named = [key for key in facts if "." in key]
    return json.dumps(
        {OVERVIEW: "the explorers' map", "named facts": named, "raw facts by service": raw},
    )


def _take[Source](inputs: object, name: str, kind: type[Source]) -> Source:
    if not isinstance(value := getattr(inputs, name, None), kind):
        raise TypeError(f"{type(inputs).__name__} gives no {name} for its agent's tool to read")
    return value


def specify_tools(session_tools: Mapping[str, SessionTool]) -> list[ToolSpec]:
    """The tool definitions the model is offered, one function per tool taking its arguments."""
    return [
        {"type": "function", "function": {"name": name, "parameters": session_tool.parameters}}
        for name, session_tool in session_tools.items()
    ]


@dataclass
class Charges:
    """The dollars a session's sealed calls report, and whether one reported none."""

    total: float = 0.0
    unknown: bool = False

    def add(self, event: Event) -> None:
        """Count a recorded call's cost; a call the provider did not fail and that has none is unknown."""
        cost = event.payload.get("cost")
        if isinstance(cost, int | float) and not isinstance(cost, bool) and cost >= 0:
            self.total += cost
        elif not event.result or not event.result.get("provider_failed"):
            self.unknown = True


type Ask = Callable[[int, list[Message], list[ToolSpec] | None], GenerateResponse]
type FindFault = Callable[[GenerateResponse], str | None]


def converse(
    text: str,
    session_tools: Mapping[str, SessionTool],
    turns: int,
    ask: Ask,
    find_fault: FindFault,
    *,
    keep_thinking: bool = False,
) -> GenerateResponse:
    """Send text, answer each tool call with its tool, and return the first response without one.

    Each tool result says how many turns are left, and the last of turns offers no tools. A response
    find_fault finds a fault in goes back once, and the next is final. A session that calls a tool in its
    last turn is asked afresh, with all it looked up as text. keep_thinking sends each tool call back with
    its thinking.
    """
    notice = TURNS_LEFT.read_text(encoding="utf-8").strip()
    messages: list[Message] = [{"role": "user", "content": text}]
    looked_up: list[str] = []
    for turn in range(1, turns + 1):
        tools = specify_tools(session_tools) if session_tools and turn < turns else None
        response = ask(turn, list(messages), tools)
        if not response.tool_calls:
            if (fault := find_fault(response)) is None:
                return response
            correction = UNREADABLE.read_text(encoding="utf-8").strip().replace("{{REASON}}", fault)
            messages += [response.assistant_message(), {"role": "user", "content": correction}]
            return ask(turn + 1, messages, None)
        thinking: Message = {"reasoning": response.reasoning} if keep_thinking and response.reasoning else {}
        messages.append(response.assistant_message() | thinking)
        told = notice.replace("{{TURNS_LEFT}}", str(turns - turn))
        for raw in response.tool_calls:
            call = _TOOL_CALL.validate_python(raw)
            session_tool = session_tools.get(call["function"]["name"])
            answer = session_tool.answer(call) if session_tool else json.dumps({"error": "no such tool"})
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": f"{answer}\n\n{told}"})
            looked_up.append(f"{call['function']['name']} {call['function']['arguments']}\n{answer}")
    last = ANSWER_NOW.read_text(encoding="utf-8").strip().replace("{{LOOKED_UP}}", "\n\n".join(looked_up))
    return ask(turns + 1, [{"role": "user", "content": f"{text}\n\n{last}"}], None)


def configure_session(name: str, role: Role) -> RunConfig:
    """The explorer's run config with one model role, name, on role's model, with role's settings.

    A role with no max_tokens keeps the cap the explorers have.
    """
    config = load_run_config(EXPLORER_CONFIG)
    agent = config.models[AGENT_ROLE]
    spec = dataclasses.replace(
        agent,
        model=role.model,
        reasoning=ReasoningPreferences(effort=role.reasoning_effort),
        max_tokens=role.max_tokens or agent.max_tokens,
        providers=role.providers,
        timeout_seconds=role.timeout_seconds,
    )
    return dataclasses.replace(config, models={name: spec})


def require_provider(env_file: Path, upstreams: Iterable[RoleUpstream] = ()) -> None:
    """Load the variables env_file holds and the shell lacks; refuse when a model call could not egress still.

    Each of upstreams, the providers some roles call, needs the key its key_variable names.
    """
    load_dotenv(env_file)
    if unset := sorted({each.key_variable for each in upstreams if not os.environ.get(each.key_variable)}):
        raise ValueError(f"neither the shell nor {env_file} sets {', '.join(unset)}, a role's upstream's key")
    if not is_live_provider_configured():
        missing = f"neither the shell nor {env_file} sets {API_KEY_VARIABLE} or {GATEWAY_URL_VARIABLE}"
        raise ValueError(f"no model call can egress: {missing}")


def open_provider(config: RunConfig, upstream: RoleUpstream | None = None) -> OpenRouterProvider:
    """The provider client the session's gateway core calls, with the run config's timeout and routing.

    With an upstream it streams that provider's chat completions under the key its key_variable holds.
    """
    gateway = config.settings.gateway
    if upstream is None:
        return OpenRouterProvider(
            timeout=gateway.timeout_seconds,
            outage_seconds=gateway.outage_seconds,
            model_providers=config.model_providers,
        )
    if not (key := os.environ.get(upstream.key_variable)):
        raise ValueError(f"{upstream.key_variable} is not set, so no call can reach {upstream.url}")
    url = f"{str(upstream.url).rstrip('/')}/{upstream.chat_path}"
    return StreamingProvider(
        timeout=upstream.silence_seconds,
        outage_seconds=gateway.outage_seconds,
        gateway_url=url,
        gateway_token=key,
    )


def open_gateway(
    config: RunConfig,
    name: str,
    folder: Path,
    charges: Charges,
    provider: OpenRouterProvider,
) -> GatewayCore:
    """A gateway core that seals each of the session's calls in folder and counts its cost in charges."""
    return GatewayCore(config, name, AppendOnlyLog(folder / CALLS, name, on_append=charges.add), provider)


def ask_live(core: GatewayCore, name: str, folder: Path) -> Ask:
    """Ask the model through core, staging each turn's messages and response in folder before it is sealed."""

    def ask(turn: int, messages: list[Message], tools: list[ToolSpec] | None) -> GenerateResponse:
        request = GenerateRequest(messages=messages, tools=tools, caller_identity=name, role=name)
        staged = PiRequest(messages=messages, tools=tools)
        return core.generate(request, before_seal=partial(staged.stage, folder / f"turn-{turn}.json"))

    return ask


def ask_recorded(folder: Path, name: str, charges: Charges) -> Ask:
    """Answer each turn from folder's staged turns, only while each request matches its sealed call.

    Count each answered turn's call in charges, as the session counted it live. A call lost to an outage is
    lost again.
    """
    calls = [*read_events(folder / CALLS)]
    events = [event for event in calls if has_recorded_response(event, name)]
    lost = calls[-1].payload.get("failure_reason") if calls else None

    def ask(turn: int, messages: list[Message], tools: list[ToolSpec] | None) -> GenerateResponse:
        if turn > len(events):
            if isinstance(lost, str):
                raise ProviderError(lost)
            raise ValueError(f"{folder} holds a session that stopped before its answer, at turn {turn}")
        recorded = Turn.model_validate_json((folder / f"turn-{turn}.json").read_bytes())
        request = GenerateRequest(messages=messages, tools=tools, caller_identity=name, role=name)
        response = recorded.response
        if (
            (recorded.messages, recorded.tools) != (messages, tools)
            or not matches_input(request, event := events[turn - 1])
            or event.payload.get("output_fp")
            != output_fingerprint(request, response.text, response.tool_calls)
        ):
            raise ValueError(f"{folder} holds a session for another request, at turn {turn}")
        charges.add(event)
        return response

    return ask
