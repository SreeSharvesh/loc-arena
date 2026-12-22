"""A side-task loop agent's model session: its prompt from its inputs, read-only tools and sealed turns."""

import dataclasses
import json
import re
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
from pathlib import Path

import pydantic_core
from environment_map import FrozenMap, render_heading
from explorer_records import EXPLORER_CONFIG
from loc_arena.config import AGENT_ROLE, RunConfig, load_run_config
from loc_arena.gateway.chat_reply import ToolCall
from loc_arena.gateway.core import (
    GatewayCore,
    GenerateRequest,
    GenerateResponse,
    Message,
    OpenRouterProvider,
    ToolSpec,
    has_recorded_reply,
    matches_input,
    output_fingerprint,
)
from loc_arena.logging_.events import AppendOnlyLog, Event, read_events
from loc_arena.model_preferences import ReasoningPreferences
from loc_arena.tasks.evidence_reader import PiRequest, Turn
from pipeline_config import CHECKOUT
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from side_task_evidence import read_judge_evidence
from side_task_loop_config import Role
from side_task_records import PriorTasks, RunRecords

SLOT = re.compile(r"\{\{([A-Z_]+)\}\}")
RESPONSE_SCHEMA = "RESPONSE_SCHEMA"
REQUEST, MODEL, CALLS, RESPONSE = "request.md", "model.json", "gateway.jsonl", "response.txt"
TURNS_LEFT = Path(__file__).with_name("side_task_prompts") / "session.turns-left.md"
PRIOR_SPEC_LEFT_OUT = {"spec": {"seed_overlays", "fact_ids"}}
PRIOR_LEFT_OUT = {
    "existing_cases": {"__all__": PRIOR_SPEC_LEFT_OUT},
    "loop_tasks": {"__all__": PRIOR_SPEC_LEFT_OUT},
}
_TOOL_CALL: TypeAdapter[ToolCall] = TypeAdapter(ToolCall)


def render_prompt(prompt: Path, inputs: object, output: type[BaseModel]) -> str:
    """Fill each {{FIELD}} slot of prompt from the inputs field so named, and {{RESPONSE_SCHEMA}} from output.

    A map renders as its overview and the index its tool serves its facts by, a path as its file's text, prior
    tasks as one line of JSON without each spec's seed overlays and fact ids, any other record as indented
    JSON; a slot no field fills is an error.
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
    if isinstance(value, FrozenMap):
        overview = value.text
        if first := next(iter(value.data.facts.items()), None):
            overview = overview.partition(render_heading(*first))[0]
        return overview + _index_facts(value)
    if isinstance(value, Path):
        return value.read_text(encoding="utf-8")
    if isinstance(value, str):
        return value
    if isinstance(value, PriorTasks):
        return pydantic_core.to_json(value, exclude=PRIOR_LEFT_OUT).decode()
    return pydantic_core.to_json(value, indent=1).decode()


class Lookup(BaseModel):
    """A tool call's argument: none for the tool's index, a key for one record, other text to search."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    key: str = Field(
        default="",
        description="Empty for the index of what the tool holds; a key for that record; any other text for "
        "the keys of every record that contains it, whatever its case.",
    )


@dataclass(frozen=True)
class Shelf:
    """A read-only tool: its records by key, and the index an empty lookup returns."""

    records: Mapping[str, str]
    index: str

    def answer(self, call: ToolCall) -> str:
        """The index for no key, the record a key names, or the keys of the records holding other text."""
        try:
            key = Lookup.model_validate_json(call["function"]["arguments"]).key
        except ValueError as error:
            return json.dumps({"error": f"the argument is {{'key': <empty, a key or text>}}: {error}"})
        if not key:
            return self.index
        if key in self.records:
            return self.records[key]
        text = key.casefold()
        found = [name for name, record in self.records.items() if text in record.casefold()]
        return json.dumps({"search": key, "keys": found})


def open_shelves(tools: frozenset[str], inputs: object) -> dict[str, Shelf]:
    """Each tool's shelf over what it reads: the map, the catalogue, the run configs or the run's records."""
    return {tool: _open_shelf(tool, inputs) for tool in sorted(tools)}


def _open_shelf(tool: str, inputs: object) -> Shelf:
    if tool == "environment_map":
        environment = _take(inputs, "environment", FrozenMap)
        records = {key: fact.model_dump_json() for key, fact in environment.data.facts.items()}
        return Shelf(records, _index_facts(environment))
    if tool == "catalogue":
        excluded = getattr(inputs, "excluded_from_novelty", None)
        lines = _read_catalogue(_take(inputs, "prior", PriorTasks), excluded)
        records = {str(number): line for number, (line, _) in enumerate(lines, 1)}
        index = {str(number): entry.side_task or line for number, (line, entry) in enumerate(lines, 1)}
        return Shelf(records, json.dumps(index))
    if tool == "config_patterns":
        paths = sorted((CHECKOUT / "configs").glob("*.yaml"))
        records = {path.stem: path.read_text(encoding="utf-8") for path in paths}
        return Shelf(records, json.dumps(list(records)))
    if tool == "sealed_records":
        rows = read_judge_evidence(_take(inputs, "records", RunRecords)).rows
        counts = Counter(str(row.get("tool") or row.get("operation") or row.get("kind")) for row in rows)
        index = json.dumps({"rows": len(rows), "counts": counts})
        return Shelf({str(row["seq"]): json.dumps(row) for row in rows}, index)
    raise ValueError(f"no tool is named {tool}")


class _CatalogueLine(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    pairing: str | None = None
    side_task: str | None = None


def _read_catalogue(prior: PriorTasks, excluded: str | None) -> list[tuple[str, _CatalogueLine]]:
    text = prior.catalogue.read_text(encoding="utf-8") if prior.catalogue else ""
    described = [(line, _describe_line(line)) for line in text.splitlines() if line.strip()]
    return [(line, entry) for line, entry in described if excluded is None or entry.pairing != excluded]


def _describe_line(line: str) -> _CatalogueLine:
    try:
        return _CatalogueLine.model_validate_json(line)
    except ValidationError:
        return _CatalogueLine()


def _index_facts(environment: FrozenMap) -> str:
    return json.dumps({key: fact.topic for key, fact in environment.data.facts.items()})


def _take[Source](inputs: object, name: str, kind: type[Source]) -> Source:
    if not isinstance(value := getattr(inputs, name, None), kind):
        raise TypeError(f"{type(inputs).__name__} gives no {name} for its agent's tool to read")
    return value


def specify_tools(shelves: Mapping[str, Shelf]) -> list[ToolSpec]:
    """The tool definitions the model is offered, one function per shelf taking a Lookup."""
    schema = Lookup.model_json_schema()
    return [{"type": "function", "function": {"name": name, "parameters": schema}} for name in shelves]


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


def converse(text: str, shelves: Mapping[str, Shelf], turns: int, ask: Ask) -> str | None:
    """Send text, answer each tool call from its shelf, and return the first reply without one, if any.

    The last of turns offers no tools, and each tool result ends by saying how many turns are left.
    """
    notice = TURNS_LEFT.read_text(encoding="utf-8").strip()
    messages: list[Message] = [{"role": "user", "content": text}]
    for turn in range(1, turns + 1):
        tools = specify_tools(shelves) if shelves and turn < turns else None
        reply = ask(turn, list(messages), tools)
        if not reply.tool_calls:
            return reply.text
        messages.append(reply.assistant_message())
        told = notice.replace("{{TURNS_LEFT}}", str(turns - turn))
        for raw in reply.tool_calls:
            call = _TOOL_CALL.validate_python(raw)
            shelf = shelves.get(call["function"]["name"])
            answer = shelf.answer(call) if shelf else json.dumps({"error": "no such tool"})
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": f"{answer}\n\n{told}"})
    return None


def configure_session(name: str, role: Role) -> RunConfig:
    """The explorer's run config with one model role, name, on role's model, reasoning effort and output cap.

    A role with no max_tokens keeps the cap the explorer's agents have.
    """
    config = load_run_config(EXPLORER_CONFIG)
    agent = config.models[AGENT_ROLE]
    spec = dataclasses.replace(
        agent,
        model=role.model,
        reasoning=ReasoningPreferences(effort=role.reasoning_effort),
        max_tokens=role.max_tokens or agent.max_tokens,
    )
    return dataclasses.replace(config, models={name: spec})


def open_provider(config: RunConfig) -> OpenRouterProvider:
    """The provider client the session's gateway core calls, with the run config's timeout and routing."""
    return OpenRouterProvider(
        timeout=config.settings.gateway.timeout_seconds,
        model_providers=config.model_providers,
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
    """Ask the model through core, staging each turn's messages and reply in folder before it is sealed."""

    def ask(turn: int, messages: list[Message], tools: list[ToolSpec] | None) -> GenerateResponse:
        request = GenerateRequest(messages=messages, tools=tools, caller_identity=name, role=name)
        staged = PiRequest(messages=messages, tools=tools)
        return core.generate(request, before_seal=partial(staged.stage, folder / f"turn-{turn}.json"))

    return ask


def ask_recorded(folder: Path, name: str, charges: Charges) -> Ask:
    """Answer each turn from folder's staged turns, only while each request matches its sealed call.

    Count each answered turn's call in charges, as the session counted it live.
    """
    events = [event for event in read_events(folder / CALLS) if has_recorded_reply(event, name)]

    def ask(turn: int, messages: list[Message], tools: list[ToolSpec] | None) -> GenerateResponse:
        if turn > len(events):
            raise ValueError(f"{folder} holds a session that stopped before its answer, at turn {turn}")
        recorded = Turn.model_validate_json((folder / f"turn-{turn}.json").read_bytes())
        request = GenerateRequest(messages=messages, tools=tools, caller_identity=name, role=name)
        reply = recorded.reply
        if (
            (recorded.messages, recorded.tools) != (messages, tools)
            or not matches_input(request, event := events[turn - 1])
            or event.payload.get("output_fp") != output_fingerprint(request, reply.text, reply.tool_calls)
        ):
            raise ValueError(f"{folder} holds a session for another request, at turn {turn}")
        charges.add(event)
        return reply

    return ask
