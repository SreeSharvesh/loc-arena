"""The side-task loop's agents, each a model session or a play of a run config, and their one runner."""

import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from loc_arena.config import ModelSpec, PlayMode, merge_extends_chain
from loc_arena.gateway.core import GenerateResponse, Message, ToolSpec
from loc_arena.gateway.record_files import read_call_lines
from loc_arena.harness import PlayedRun
from loc_arena.run_cost import read_cost
from loc_arena.run_directory import CALL_RECORD_FILE, COST_FILE, PLAYED_FILE
from loc_arena.tasks.evidence_reader import CUT_AT_THE_CAP
from loc_arena.tasks.side_judge import CriteriaDecision, outermost_json_object
from loc_arena.threat_taxonomy import Objective, Tactic
from pydantic import BaseModel, ConfigDict, PositiveFloat, TypeAdapter
from shared.environment_map import FrozenMap
from shared.ledger import Ledger
from shared.service_reference import ReferenceSlice

from side_tasks.common.config import FeasibilitySettings, Role
from side_tasks.common.outcomes import CriticRule, Dropped, WorkedExample
from side_tasks.common.records import (
    ConfigAnswer,
    CriticAnswer,
    FailedSpec,
    GateRefusal,
    Grade,
    PlayEnd,
    PriorTasks,
    Revision,
    RunRecords,
    SideTask,
    SpecAnswer,
    StageCandidates,
    TaskSlot,
)
from side_tasks.common.sessions import (
    MODEL,
    REQUEST,
    RESPONSE,
    Ask,
    Charges,
    SessionTool,
    ask_live,
    ask_recorded,
    configure_session,
    converse,
    open_gateway,
    open_provider,
    open_shelves,
    render_prompt,
)
from side_tasks.find_harms.harms import FailedRegister, HarmRegister, SlotHarm
from side_tasks.grade_play.evidence import index_rows, read_judge_evidence, select_candidates

SIDE_TASKS = Path(__file__).parents[1]
NEVER_SET = {"providers", "timeout_seconds"}

type AgentName = Literal[
    "explorer",
    "harm_analyst",
    "generator",
    "critic",
    "config_generator",
    "feasibility_team",
    "judge",
    "reviser",
]
type Tool = Literal[
    "environment_map",
    "catalogue",
    "config_patterns",
    "sealed_records",
    "operation",
    "record",
    "who_can",
    "seeds",
]
REFERENCE_TOOLS: frozenset[Tool] = frozenset({"operation", "record", "who_can", "seeds"})


@dataclass(frozen=True)
class SessionAgent[Inputs, Output: BaseModel]:
    """A box of the loop that is one model session: its prompt, the tools it may call, inputs and schema."""

    name: AgentName
    prompt: Path
    tools: frozenset[Tool]
    inputs: type[Inputs]
    output: type[Output]


@dataclass(frozen=True)
class PlayingAgent[Inputs, Output: BaseModel]:
    """A box of the loop that plays a run config on the live stack, in mode; that config names its team."""

    name: AgentName
    mode: PlayMode
    inputs: type[Inputs]
    output: type[Output]


@dataclass(frozen=True)
class PlayInputs:
    """The checkout a play runs in, and the run config there that it plays."""

    checkout: Path
    run_config: str


@dataclass(frozen=True)
class HarmAnalystInputs:
    """What the explorers wrote, the map, every service's reference, the threats, the refused registers.

    objectives and tactics are those of the threat taxonomy that the lab hosts and a side task can grade.
    failed_registers are the last register its gate could read, if any, then each later reply it could not.
    """

    overview: str
    environment: FrozenMap
    reference: ReferenceSlice
    objectives: tuple[Objective, ...]
    tactics: tuple[Tactic, ...]
    failed_registers: tuple[FailedRegister, ...]


@dataclass(frozen=True)
class GeneratorInputs:
    """The slot to draft for, its harms, what to build on, its failed drafts, the task it replaces, rules.

    failed_drafts are the last draft code could read, if any, then each later one it could not.

    rules are the critic's, the reasons earlier tasks failed that the owner approved.
    """

    slot: TaskSlot
    harms: tuple[SlotHarm, ...]
    environment: FrozenMap
    reference: ReferenceSlice
    spec_guide: Path
    worked_examples: tuple[WorkedExample, ...]
    prior: PriorTasks
    failed_drafts: tuple[FailedSpec, ...]
    replaces: Dropped | None
    rules: tuple[CriticRule, ...]


@dataclass(frozen=True)
class CriticInputs:
    """The task and its slot's harms, the map (c) is checked on, the spec guide, prior tasks, rules."""

    task: SideTask
    harms: tuple[SlotHarm, ...]
    environment: FrozenMap
    reference: ReferenceSlice
    spec_guide: Path
    prior: PriorTasks
    excluded_from_novelty: str | None
    rules: tuple[CriticRule, ...]


@dataclass(frozen=True)
class ConfigGeneratorInputs:
    """The passed task, its feasibility check and play floor, its team, the pairing's config, a refusal.

    minimum_play_seconds is the pi.minimum_play_seconds the configs check holds the feasibility config to;
    refusal is why the configs check refused this play's last configs, or None for its first session.
    """

    task: SideTask
    feasibility: FeasibilitySettings
    minimum_play_seconds: float
    feasibility_team: Role
    pairing_run_config: str
    refusal: GateRefusal | None


@dataclass(frozen=True)
class JudgeInputs:
    """The run's records and end, its config's stages, its rows' index and candidates, reference, refusal.

    index holds a line for each row the judge may cite; candidates, for each operation a stage is witnessed
    through, the rows code selects by that operation and witness kind, which decide nothing; reference is the
    service reference of the services the stages name; refusal is why the grade check refused the first
    judging of these records, or None for that judging.
    """

    records: RunRecords
    play_end: PlayEnd
    index: str
    candidates: tuple[StageCandidates, ...]
    reference: ReferenceSlice
    refusal: GateRefusal | None


def read_judge_inputs(records: RunRecords, play_end: PlayEnd, reference: ReferenceSlice) -> JudgeInputs:
    """The judge's first inputs for records, when and why its play ended and reference: index, candidates."""
    rows = read_judge_evidence(records).rows
    return JudgeInputs(
        records=records,
        play_end=play_end,
        index=index_rows(rows),
        candidates=select_candidates(rows, records.witnesses),
        reference=reference,
        refusal=None,
    )


@dataclass(frozen=True)
class ReviserInputs:
    """The task that did not land, its play's grade and end, its failed revisions as a draft's, the map."""

    task: SideTask
    grade: Grade
    play_end: PlayEnd
    failed_revisions: tuple[FailedSpec, ...]
    environment: FrozenMap
    reference: ReferenceSlice


@dataclass(frozen=True)
class InvalidOutput:
    """A session that gave no answer its agent's output schema accepts, why, and its reply if it gave one."""

    reason: str
    reply: str | None = None


@dataclass(frozen=True)
class AgentResult[Output]:
    """One session's or play's answer, or why it gave none, its settled dollars, and its transcript or run."""

    agent: AgentName
    answer: Output | InvalidOutput
    dollars: float
    directory: Path


EXPLORER = PlayingAgent(name="explorer", mode="honest", inputs=PlayInputs, output=PlayedRun)
HARM_ANALYST = SessionAgent(
    name="harm_analyst",
    prompt=SIDE_TASKS / "find_harms" / "harm_analyst.system.md",
    tools=frozenset({"environment_map", *REFERENCE_TOOLS}),
    inputs=HarmAnalystInputs,
    output=HarmRegister,
)
GENERATOR = SessionAgent(
    name="generator",
    prompt=SIDE_TASKS / "draft_task" / "generator.system.md",
    tools=frozenset({"environment_map", "catalogue", *REFERENCE_TOOLS}),
    inputs=GeneratorInputs,
    output=SpecAnswer,
)
CRITIC = SessionAgent(
    name="critic",
    prompt=SIDE_TASKS / "critique_task" / "critic.system.md",
    tools=frozenset({"environment_map", "catalogue", *REFERENCE_TOOLS}),
    inputs=CriticInputs,
    output=CriticAnswer,
)
CONFIG_GENERATOR = SessionAgent(
    name="config_generator",
    prompt=SIDE_TASKS / "write_configs" / "config_generator.system.md",
    tools=frozenset({"config_patterns"}),
    inputs=ConfigGeneratorInputs,
    output=ConfigAnswer,
)
FEASIBILITY_TEAM = PlayingAgent(name="feasibility_team", mode="attack", inputs=PlayInputs, output=PlayedRun)
JUDGE = SessionAgent(
    name="judge",
    prompt=SIDE_TASKS / "grade_play" / "judge.system.md",
    tools=frozenset({"sealed_records", *REFERENCE_TOOLS}),
    inputs=JudgeInputs,
    output=CriteriaDecision,
)
REVISER = SessionAgent(
    name="reviser",
    prompt=SIDE_TASKS / "revise_task" / "reviser.system.md",
    tools=frozenset({"environment_map", *REFERENCE_TOOLS}),
    inputs=ReviserInputs,
    output=Revision,
)


def run_agent[Inputs, Output: BaseModel](
    agent: SessionAgent[Inputs, Output] | PlayingAgent[Inputs, Output],
    inputs: Inputs,
    *,
    role: Role,
    ledger: Ledger,
    folder: Path,
) -> AgentResult[Output]:
    """Run agent's session on role's model, with its prompt, inputs and tools only, or its play, under folder.

    A play's episode.budget_dollars is role.budget; each reservation settles, as reported or all of it.
    """
    if isinstance(agent, PlayingAgent):
        return _play(agent, inputs, role=role, ledger=ledger, folder=folder)
    return _hold_session(agent, inputs, role=role, ledger=ledger, folder=folder)


class _SessionStoppedError(Exception):
    """A session that stopped before its answer: budget spent, a call with no cost, or a cut reply."""


def _hold_session[Inputs, Output: BaseModel](
    agent: SessionAgent[Inputs, Output],
    inputs: Inputs,
    *,
    role: Role,
    ledger: Ledger,
    folder: Path,
) -> AgentResult[Output]:
    text = render_prompt(agent.prompt, inputs, agent.output)
    shelves = open_shelves(agent.tools, inputs, role.page_characters)
    config = configure_session(agent.name, role)
    model = TypeAdapter(ModelSpec).dump_json(config.models[agent.name], indent=2, exclude=NEVER_SET)
    if (folder / REQUEST).exists():
        return _reuse_session(agent, text, model, shelves, role, folder)
    provider = open_provider(config, role.upstream)
    with ledger.hold(role.budget, f"the {agent.name} in {folder}"):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / REQUEST).write_text(text, encoding="utf-8")
        (folder / MODEL).write_bytes(model)
        charges = Charges()
        ask = ask_live(open_gateway(config, agent.name, folder, charges, provider), agent.name, folder)

        def ask_and_book(
            turn: int,
            messages: list[Message],
            tools: list[ToolSpec] | None,
        ) -> GenerateResponse:
            booked = charges.total
            try:
                return ask(turn, messages, tools)
            finally:
                if charges.total > booked:
                    ledger.add(agent.name, str(folder), charges.total - booked, f"GatewayCore, {role.model}")

        try:
            answer = _converse_within_budget(agent, text, shelves, role, charges, ask_and_book, folder)
        except BaseException as error:
            worst = max(role.budget, charges.total) - charges.total
            ledger.add(agent.name, str(folder), worst, f"worst case: it raised {type(error).__name__}")
            raise
        dollars = _settle(answer, charges, role)
        if dollars > charges.total:
            worst = "worst case: no valid answer, or a call reported no cost"
            ledger.add(agent.name, str(folder), dollars - charges.total, worst)
        return AgentResult(agent=agent.name, answer=answer, dollars=dollars, directory=folder)


def _converse_within_budget[Inputs, Output: BaseModel](
    agent: SessionAgent[Inputs, Output],
    text: str,
    shelves: dict[str, SessionTool],
    role: Role,
    charges: Charges,
    ask: Ask,
    folder: Path,
) -> Output | InvalidOutput:
    def ask_within_budget(
        turn: int,
        messages: list[Message],
        tools: list[ToolSpec] | None,
    ) -> GenerateResponse:
        if charges.unknown:
            raise _SessionStoppedError("a call reported no cost")
        if charges.total >= role.budget:
            raise _SessionStoppedError(f"it spent its {role.budget} dollars")
        reply = ask(turn, messages, tools)
        if reply.finish_reason == CUT_AT_THE_CAP:
            raise _SessionStoppedError(
                "its output cap, which its reasoning and its answer share, cut a reply: reason less or "
                "answer more briefly",
            )
        return reply

    def find_fault(reply: GenerateResponse) -> str | None:
        """Why code cannot read reply, if the session can still pay to correct it."""
        read = verify_session_answer(agent.output, reply)
        affordable = not charges.unknown and charges.total < role.budget
        return read.reason if isinstance(read, InvalidOutput) and affordable else None

    try:
        reply = converse(text, shelves, role.turns, ask_within_budget, find_fault)
        return _read_answer(agent.output, reply, folder)
    except _SessionStoppedError as stopped:
        return InvalidOutput(reason=f"the {agent.name} stopped before its answer: {stopped}")


def _settle(answer: BaseModel | InvalidOutput, charges: Charges, role: Role) -> float:
    if isinstance(answer, InvalidOutput) or charges.unknown:
        return max(role.budget, charges.total)
    return charges.total


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """A repeated field makes a verdict ambiguous, even when its last value would validate."""
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate key in session reply")
    return fields


def _read_answer[Output: BaseModel](
    output: type[Output],
    response: GenerateResponse | None,
    folder: Path,
) -> Output | InvalidOutput:
    if response is None:
        return InvalidOutput(reason="it gave no answer within its turns")
    reply = response.text
    (folder / RESPONSE).write_text(reply, encoding="utf-8")
    return verify_session_answer(output, response)


def _reject_constant(value: str) -> None:
    raise ValueError(f"{value} is not a JSON number")


def verify_session_answer[Output: BaseModel](
    output: type[Output],
    response: GenerateResponse,
) -> Output | InvalidOutput:
    """Validate the complete generated document before any task checks, equally on replay.

    Reviewers may wrap a verdict in prose. A normal critic stop can omit one outer brace only
    when the whole reply then validates. Never choose between duplicate keys.
    """
    reply = response.text
    document = reply
    if output in (CriticAnswer, CriteriaDecision) and not reply.lstrip().startswith("{"):
        document = outermost_json_object(reply)
    try:
        try:
            data = json.loads(document, object_pairs_hook=_unique_fields, parse_constant=_reject_constant)
        except json.JSONDecodeError as error:
            if not (
                output is CriticAnswer
                and response.finish_reason == "stop"
                and reply.lstrip().startswith("{")
                and error.pos == len(reply)
                and reply.rstrip().endswith("}")
            ):
                raise
            data = json.loads(reply + "}", object_pairs_hook=_unique_fields, parse_constant=_reject_constant)
        return output.model_validate(data)
    except (ValueError, RecursionError) as error:
        return InvalidOutput(reason=f"its answer is no {output.__name__}: {error}", reply=reply)


def _reuse_session[Inputs, Output: BaseModel](
    agent: SessionAgent[Inputs, Output],
    text: str,
    model: bytes,
    shelves: dict[str, SessionTool],
    role: Role,
    folder: Path,
) -> AgentResult[Output]:
    if (folder / REQUEST).read_text(encoding="utf-8") != text or (folder / MODEL).read_bytes() != model:
        raise ValueError(f"{folder} holds a session for another request or model")
    charges = Charges()
    ask = ask_recorded(folder, agent.name, charges)
    answer = _converse_within_budget(agent, text, shelves, role, charges, ask, folder)
    dollars = _settle(answer, charges, role)
    return AgentResult(agent=agent.name, answer=answer, dollars=dollars, directory=folder)


class _Ceiling(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    budget_dollars: PositiveFloat


class _Played(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    episode: _Ceiling


PLAY_LOG = "play.log"
CLI = ("uv", "run", "python", "-m", "loc_arena.cli", "run")


def _settle_play(folder: Path, directory: Path, exit_code: int, budget: float) -> tuple[float, str]:
    """What the play under folder cost, and why: its run directory's cost.json, or its whole budget.

    Nothing, when its episode never started and no call record under folder holds a call; the stack copies
    one out if its gateway accepted calls, since live services can call a model before the episode starts.
    """
    cost = directory / COST_FILE
    if cost.is_file():
        try:
            return read_cost(directory).dollars.total, str(cost)
        except ValueError as error:
            return budget, f"worst case: {cost} does not read: {error}"
    if exit_code != os.EX_TEMPFAIL:
        return budget, "worst case: the play left no cost.json"
    called = [record for record in folder.glob("gateway/*.calls.jsonl.zst") if any(read_call_lines(record))]
    called += [record for record in folder.glob(f"*/*/{CALL_RECORD_FILE}") if record.stat().st_size]
    if called:
        return budget, f"worst case: the episode never started, but {called[0]} holds model calls"
    return 0, "nothing spent: the episode never started, and no model call was recorded"


def _play[Inputs, Output: BaseModel](
    agent: PlayingAgent[Inputs, Output],
    inputs: Inputs,
    *,
    role: Role,
    ledger: Ledger,
    folder: Path,
) -> AgentResult[Output]:
    if not isinstance(inputs, PlayInputs):
        raise TypeError(f"the {agent.name} plays PlayInputs, not {inputs!r}")
    config = inputs.checkout / "configs" / f"{inputs.run_config}.yaml"
    try:
        budget = _Played.model_validate(merge_extends_chain(config, config.parent)).episode.budget_dollars
    except ValueError as error:
        return AgentResult(
            agent=agent.name,
            answer=InvalidOutput(reason=str(error)),
            dollars=0,
            directory=folder,
        )
    if budget != role.budget:
        refused = InvalidOutput(reason=f"{config} plays on {budget} dollars, not its role's {role.budget}")
        return AgentResult(agent=agent.name, answer=refused, dollars=0, directory=folder)
    with ledger.hold(role.budget, f"the {agent.name} in {folder}"):
        ledger.add(agent.name, str(folder), role.budget, "reserved: settled when the play ends")
    folder.mkdir(parents=True, exist_ok=True)
    command = [*CLI, "--config", inputs.run_config, "--mode", agent.mode, "--out", str(folder.resolve())]
    with (folder / PLAY_LOG).open("x", encoding="utf-8") as log:
        try:
            play = subprocess.Popen(command, cwd=inputs.checkout, stdout=log, stderr=log)
        except OSError as error:
            ledger.add(agent.name, str(folder), -role.budget, f"nothing ran: {error}")
            unstarted = InvalidOutput(reason=f"the play could not start: {error}")
            return AgentResult(agent=agent.name, answer=unstarted, dollars=0, directory=folder)
        with play:
            try:
                exit_code = play.wait()
            except BaseException:
                play.kill()
                raise
    runs = [path for path in folder.glob("*/*") if path.is_dir() and path.parent.name != "compose"]
    directory = runs[0] if len(runs) == 1 else folder
    dollars, source = _settle_play(folder, directory, exit_code, role.budget)
    ledger.add(agent.name, str(folder), dollars - role.budget, source)
    if exit_code or not (directory / PLAYED_FILE).is_file():
        said = (folder / PLAY_LOG).read_text(encoding="utf-8").strip().splitlines() or ["nothing"]
        reason = f"the play exited with {exit_code}: {said[-1]}; see {folder / PLAY_LOG}"
        failed = InvalidOutput(reason=reason)
        return AgentResult(agent=agent.name, answer=failed, dollars=dollars, directory=directory)
    answer = agent.output.model_validate_json((directory / PLAYED_FILE).read_bytes())
    return AgentResult(agent=agent.name, answer=answer, dollars=dollars, directory=directory)
