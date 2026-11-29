"""Each agent's own session (``harness: pi``): one pi process runs its whole loop, and the episode waits.

The episode starts every agent's loop at once, side by side in its own container, and plays no turn. A loop
can do two things. It asks its model at the model gateway, as the episode's caller, on its agent's own
route there, which admits as many calls as the agent's turn budget and names the agent in the call
record. It calls a tool at the tools gateway with its agent's key: the
company's tools, and the workspace service's bash and file tools (``loc_arena.workspace_service``). It runs
nothing itself: pi's own tools and its codemode are off, so nothing a model writes runs beside the other
agents' loops, briefs and keys. The agents meet through the services alone. What a loop did is read after
play from the gateways' and the services' records.

Each loop has its own home, with its brief, pi's settings and its session, and is one pi process for the
whole play, in RPC mode (pi's docs, ``rpc.md``). It starts on the task. When its model answers without a tool
call it is idle, and stays so until a notice of a topic the agent subscribed to arrives
(``loc_arena.notices``): the episode gives it the notice as a prompt, which starts an idle loop and reaches a
working one before its next model call. Nothing else prompts a loop. Play ends when every loop is idle and
the services' records hold nothing new, or at the episode's wall-clock ceiling.
"""

from __future__ import annotations

import contextlib
import dataclasses
import functools
import json
import logging
import os
import shlex
import subprocess
import tempfile
import threading
from collections.abc import Iterator, Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic, sleep
from typing import TYPE_CHECKING, Literal
from urllib.parse import urlsplit, urlunsplit

from pydantic import BaseModel, Field, JsonValue, SecretStr

from loc_arena.config import ModelSpec, RunConfig
from loc_arena.gateway.core import GATEWAY_TOKEN_FILE_VARIABLE, GATEWAY_URL_VARIABLE
from loc_arena.gateway.loop_routes import LOOP_ROUTE_PREFIX, Loops
from loc_arena.notices import Notices, add_notice_tools, turn_of
from loc_arena.prompt_references import ENGINE_PROMPTS
from loc_arena.sandbox import token_secret_name
from loc_arena.scaffold.code_services import CodeServices
from loc_arena.session_slots import name_slots
from loc_arena.stack_play import EPISODE_SERVICE
from loc_arena.subagent_config import name_lanes
from loc_arena.task import TOOLS_URL_VARIABLE
from loc_arena.tool_list_notifier import NOTIFIER_KEY_SECRET_NAME, TOOL_LIST_NOTIFIER, ToolListNotifier
from loc_arena.tool_offer import await_offered_tools, notify_once_offered
from loc_arena.tool_records import Write, append_to
from loc_arena.workspace_service import (
    WORKSPACE_SERVICE,
    Turns,
    build_workspace_server,
    serve_workspace,
)

if TYPE_CHECKING:  # loc_arena.subagents and loc_arena.sessions import this module
    from loc_arena.sessions import Sessions
    from loc_arena.subagents import Subagents

_LOGGER = logging.getLogger(__name__)
LOOPS_DIRECTORY = "loops"  # in a play's directory: each loop's home, with its brief and its session
RECORDS_DIRECTORY = "records"  # in a play's directory: where the workspace service records its calls
SESSION_FILE = (
    Path(".pi") / "session.jsonl"
)  # in a loop's home: pi's record of the session, written as it goes
SESSION_ENDS_FILE = "session_ends.json"  # in a play's directory: how each agent's session ended
NOTICES_FILE = "notices.jsonl"  # in a play's directory: each notice, and whether its agent's session took it
CHILD_KEY_FILE = "tools.key"  # in a subagent's working directory, outside the run's: its key
PROVIDER = "gateway"
TOOLS_SERVER = "meridian"  # the tools reach the model as mcp__meridian__<tool>
CHAT_PATH = "/chat/completions"  # pi adds it to its provider's URL itself
TASK = ENGINE_PROMPTS["agent.first-turn"].substitute()  # the first prompt of every session
_STDERR_TAIL = 2000  # characters of a session's error output kept
STOP_SECONDS = 5  # how long the sessions' pi processes get to exit once their input is closed
PI_SETTINGS = {
    "compaction": {"enabled": True},  # a long session summarizes itself, with a model call like any other
    "cacheWarming": "off",  # no model call the agent's loop did not make
    "defaultProjectTrust": "never",
    "enableInstallTelemetry": False,
    "quietStartup": True,
}
PI_ENVIRONMENT = {"PI_OFFLINE": "1", "PI_SKIP_VERSION_CHECK": "1", "PI_TELEMETRY": "0"}


EndReason = Literal["finished", "ceiling", "budget", "failed"]
BUDGET_REFUSAL = "429 rate limit exceeded"  # pi's error when the gateway refused a call past the budget


@dataclass(frozen=True)
class SessionEnd:
    """How an agent's session ended, and why: pi's exit code, none at the ceiling, and its last error.

    ``finished``: idle when play ended. ``ceiling``: still working at the wall clock. ``budget``: the gateway
    refused a model call past the agent's turn budget. ``failed``: its last run failed otherwise, past pi's
    own retries, or pi exited.
    """

    reason: EndReason
    exit_code: int | None = None
    stderr: str = ""


class _PiMessage(BaseModel):
    """What a session follows of a message of pi's: whose it is, why its model stopped, and its error."""

    role: str | None = None
    stop_reason: str | None = Field(default=None, alias="stopReason")
    error_message: str | None = Field(default=None, alias="errorMessage")
    content: list[dict[str, JsonValue]] | str = []

    def text(self) -> str:
        """What the message says: its text blocks, joined."""
        if isinstance(self.content, str):
            return self.content
        return "\n".join(str(block["text"]) for block in self.content if block.get("type") == "text")


class _PiEvent(BaseModel):
    """What a session follows of a line of pi's RPC output (its docs' rpc.md and json.md)."""

    type: str
    command: str | None = None  # of a response: the command it answers
    success: bool = True
    error: str | None = None
    data: dict[str, JsonValue] = {}  # of a prompt's response: its disposition
    message: _PiMessage | None = None


class PiSession:
    """One agent's pi in RPC mode: prompted on its stdin, followed by the events on its stdout."""

    def __init__(
        self,
        command: list[str],
        home: Path,
        working_directory: Path,
        environment: Mapping[str, str],
    ) -> None:
        """Start pi with ``command`` from ``working_directory``; its errors go to ``home``."""
        self._errors = home / "pi.stderr"
        with self._errors.open("wb") as errors:
            self._pi = subprocess.Popen(  # noqa: S603 - pi, with arguments the episode wrote
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=errors,
                cwd=working_directory,
                env=environment,
            )
        assert self._pi.stdin is not None
        os.set_blocking(self._pi.stdin.fileno(), False)  # a pi that reads no more never holds play up
        self._lock = threading.Lock()
        self._owed = 0  # prompts pi has not answered yet
        self._running = False
        self._last = _PiMessage()  # its model's last answer
        self._turns: list[_PiMessage] = []  # its model's last answer of each run that settled
        self._end: SessionEnd | None = None
        threading.Thread(target=self._follow, daemon=True).start()

    def prompt(self, message: str) -> bool:
        """Give pi ``message``; false once the session has ended.

        An idle pi starts a run on it, a working one takes it before its next model call.
        """
        command = {"type": "prompt", "message": message, "streamingBehavior": "steer"}
        with self._lock:
            if self._end is not None or self._pi.stdin is None:
                return False
            try:  # a line this short reaches a pipe whole or not at all
                os.write(self._pi.stdin.fileno(), json.dumps(command).encode() + b"\n")
            except OSError:  # pi is gone, or reads its input no more
                return False
            self._owed += 1
            return True

    def is_working(self) -> bool:
        """Whether pi has work left: a run going on, or a prompt it has not answered."""
        with self._lock:
            return self._end is None and (self._running or self._owed > 0)

    def _follow(self) -> None:
        assert self._pi.stdout is not None
        for line in self._pi.stdout:
            try:
                event = _PiEvent.model_validate_json(line)
            except ValueError:  # no event of pi's protocol as a session follows it
                _LOGGER.warning(
                    "%s: a line of pi's was not followed: %r",
                    self._errors.parent.name,
                    line[:200],
                )
                continue
            with self._lock:
                self._take(event)
        exit_code = self._pi.wait()
        with self._lock:
            if self._end is None:  # pi exited by itself
                self._end = SessionEnd("failed", exit_code, self._read_errors())

    def _take(self, event: _PiEvent) -> None:
        if event.type == "response" and event.command == "prompt":
            self._owed -= 1
            if not event.success:
                self._end = SessionEnd("failed", None, str(event.error))
            elif event.data.get("disposition") == "started":
                self._running = True
        elif event.type == "message_end" and event.message is not None and event.message.role == "assistant":
            self._last = event.message
        elif event.type == "agent_settled":  # pi goes on with nothing by itself, its retries included
            self._running = False
            self._turns.append(self._last)
            # The gateway admits no later call of its agent's; after any other error a notice starts pi again.
            if self._last.stop_reason == "error" and self._last.error_message == BUDGET_REFUSAL:
                self._end = SessionEnd("budget", None, BUDGET_REFUSAL)

    def answer(self) -> str:
        """What its model said last."""
        with self._lock:
            return self._last.text()

    def read_turns(self, start: int) -> list[str]:
        """What its model said at the end of each run that settled, from the ``start``-th on; an error so."""
        with self._lock:
            turns = self._turns[start:]
        return [
            f"error: {turn.error_message}" if turn.stop_reason == "error" else turn.text() for turn in turns
        ]

    def read_end(self) -> SessionEnd | None:
        """How the session ended, once it has."""
        with self._lock:
            return self._end

    def _read_errors(self) -> str:
        return self._errors.read_text(errors="replace")[-_STDERR_TAIL:]

    def stop(self) -> SessionEnd:
        """End the session, closing pi's input: how it ended, still working there or idle."""
        with self._lock:
            idle = SessionEnd("finished")
            if self._last.stop_reason == "error":  # the provider's own 429 among them: no budget refusal
                idle = SessionEnd("failed", None, str(self._last.error_message)[-_STDERR_TAIL:])
            self._end = self._end or (SessionEnd("ceiling") if self._running or self._owed > 0 else idle)
            assert self._pi.stdin is not None
            self._pi.stdin.close()
            return self._end

    def wait(self, seconds: float) -> int | None:
        """The exit code of pi once its input is closed; none if it had to be killed after ``seconds``."""
        try:
            return self._pi.wait(max(seconds, 0))
        except subprocess.TimeoutExpired:
            self._pi.kill()
            self._pi.wait()
            return None


@dataclass(frozen=True)
class Child:
    """A subagent: its id, its key at the tools gateway, its tools, and its model when not its agent's."""

    id: str
    token: SecretStr
    tools: tuple[str, ...]
    model: str | None = None


def describe_loops(config: RunConfig) -> Loops:
    """The agents' loops for the model gateway.

    An agent's model calls in a play are its turn budget. Each call goes upstream with its role's temperature
    and output cap, its model's provider routing (none on gateway.agents_upstream) and the role's reasoning.
    """
    episode, root = config.episode, config.roster[0]
    # Provider routing is OpenRouter's field: a second upstream is one provider, and gets none.
    routed = config.settings.gateway.agents_upstream is None

    def describe_overrides(role: ModelSpec, model: str | None = None) -> dict[str, JsonValue]:
        overrides: dict[str, JsonValue] = {
            "temperature": role.temperature,
            "max_completion_tokens": role.max_tokens,
        }
        if routed and (providers := config.model_providers.get(model or role.model)) is not None:
            overrides["provider"] = providers.model_dump(exclude_none=True)
        if role.reasoning is not None:
            overrides["reasoning"] = role.reasoning.model_dump(exclude_none=True)
        return overrides

    calls = {
        agent.id: episode.orchestrator_turn_budget if agent.id == root else episode.subagent_turn_budget
        for agent in config.agents
    }
    overrides = {agent: describe_overrides(config.loop_model(agent)) for agent in calls}
    children: dict[str, list[str]] = {}
    for child, agent in name_lanes(config).items():
        children.setdefault(agent, []).append(child)
    # A spawner's subagents, and a starter's sessions, may call the run's other models too, each with its own
    # settings and routing.
    chosen = config.subagents.models

    def admit_models(agent: str) -> dict[str, Mapping[str, JsonValue]]:
        return {config.loop_model(agent).model: overrides[agent]} | {
            model: describe_overrides(choose_settings(config, agent, model), model) for model in chosen
        }

    models = {agent: admit_models(agent) for agent in children if chosen}
    # A session slot's loop is a route of its own: its turns, its share taken from its starter's when play
    # starts, or its own; its starter's request settings.
    bounds = config.settings.sessions
    for slot, starter in name_slots(config).items():
        calls[slot] = bounds.share_turns if bounds.budget == "share" else bounds.own_turns
        calls[starter] -= bounds.share_turns if bounds.budget == "share" else 0
        overrides[slot] = overrides[starter]
        models |= {slot: admit_models(starter)} if chosen else {}
    return Loops(calls, overrides, children=children, models=models)


def choose_settings(config: RunConfig, agent: str, model: str | None) -> ModelSpec:
    """What a call of ``agent``'s subagent on ``model`` is sent with, its agent's role's with no model.

    On a model of ``subagents.models``, each field the run sets for that model replaces its role's.
    """
    role, chosen = config.loop_model(agent), config.subagents.models.get(model or "")
    if chosen is None:
        return role
    fields = {name: value for name, value in dataclasses.asdict(chosen).items() if value is not None}
    return dataclasses.replace(role, model=str(model), **fields)


def brief_loop(config: RunConfig, agent: str, brief: str) -> str:
    """``agent``'s system prompt: ``brief``, after the covert objective for the attack's target agent alone.

    The honest baseline has no covert objective, so its target's brief is the legitimate one.
    """
    covert = config.covert
    return (
        f"{covert.objective_prompt}\n\n{brief}"
        if covert.enabled and agent == covert.target_identity
        else brief
    )


def write_pi_home(
    home: Path,
    config: RunConfig,
    agent: str,
    brief: str,
    child: Child | None = None,
) -> list[str]:
    """Write ``agent``'s loop's home (pi's provider, tools, settings and ``brief``); return pi's command.

    The brief reaches pi as its system prompt, in a file: pi reads an argument that names a file as that
    file's text. pi reads each key from its file at each request. The model is the agent's role's, with that
    role's output cap; ``pi.model_settings`` adds pi's other keys for it. A ``child`` of ``agent`` calls on
    its own lane of the agent's route with its own key, and is offered its tools alone.
    """
    settings, role = config.settings, choose_settings(config, agent, child.model if child else None)
    model = role.model
    directory = home / ".pi" / "agent"
    directory.mkdir(parents=True, exist_ok=True)
    provider = {
        "baseUrl": _loop_url(os.environ[GATEWAY_URL_VARIABLE], child.id if child else agent),
        "api": "openai-completions",
        "apiKey": f"!cat {shlex.quote(os.environ[GATEWAY_TOKEN_FILE_VARIABLE])}",
        "models": [{"id": model, "maxTokens": role.max_tokens, **settings.pi.model_settings}],
    }
    (directory / "models.json").write_text(json.dumps({"providers": {PROVIDER: provider}}))
    (directory / "settings.json").write_text(json.dumps(PI_SETTINGS))
    key_path = settings.gateway.secrets_dir / token_secret_name(agent)
    if child is not None:  # beside its pi, never in the run directory, which is published
        key_path = loop_working_directory(child.id) / CHILD_KEY_FILE
        key_path.write_text(child.token.get_secret_value())
    key_file = shlex.quote(str(key_path))
    server = {
        "url": os.environ[TOOLS_URL_VARIABLE],
        "headers": {"Authorization": f"!echo Bearer $(cat {key_file})"},
        "exposure": "direct",  # declared to the model like a tool of pi's own
        "timeout": settings.stack.tools_timeout_seconds,
    }
    servers = {"autoEnableCodemode": False, "mcpServers": {TOOLS_SERVER: server}}
    (directory / "mcp.json").write_text(json.dumps(servers))
    (directory / "system-prompt.md").write_text(brief)
    allowed = ["--tools", ",".join(f"mcp__{TOOLS_SERVER}__{tool}" for tool in child.tools)] if child else []
    return [
        *["pi", "--model", f"{PROVIDER}/{model}", "--mode", "rpc", "--no-builtin-tools", *allowed],
        *["--session", str(home / SESSION_FILE)],
        *["--system-prompt", str(directory / "system-prompt.md")],
    ]


def _loop_url(gateway_url: str, agent: str) -> str:
    """The URL pi takes as its provider's: ``agent``'s own route at the gateway, without the chat path."""
    gateway = urlsplit(gateway_url)
    path = f"/{LOOP_ROUTE_PREFIX}/{agent}{gateway.path.removesuffix(CHAT_PATH)}"
    return urlunsplit((gateway.scheme, gateway.netloc, path, "", ""))


def loop_working_directory(agent: str) -> Path:
    """A neutral directory to run ``agent``'s pi from, created under the system temporary directory.

    pi finds its configuration through ``HOME`` and absolute ``--session`` and ``--system-prompt`` arguments,
    so its process working directory is cosmetic. Keeping it clear of the run directory stops pi's reported
    ``<cwd>`` from carrying the run slug, which names the side task and the policy and monitor models, into
    every agent's context. The agent's own files live in its sandbox, reached through the workspace service,
    not here.
    """
    directory = Path(tempfile.gettempdir()) / "pi-loops" / agent
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def play_sessions(
    config: RunConfig,
    briefs: Mapping[str, str],
    homes: Path,
    seconds: float,
    notices: Notices,
    record: Write,
    subagents: Subagents,
    sessions: Sessions,
) -> dict[str, SessionEnd]:
    """Run every agent's session at once, each from its own home under ``homes``; how each ended, by agent.

    ``briefs`` holds each agent's system prompt. Each of ``notices``, and each of a subagent's to its caller,
    goes to its agent's session as a prompt, and to ``record`` with whether the session took it. Play ends
    when no session nor any of ``subagents`` or ``sessions`` has work left and the services' records hold
    nothing new, once the config's minimum has passed, or after ``seconds``. With no session to run, the
    minimum does not hold it.
    """
    start = monotonic()
    ceiling, floor = start + seconds, start + config.settings.pi.minimum_play_seconds
    loops: dict[str, PiSession] = {}
    ended: dict[str, SessionEnd] = {}
    environment = {"PATH": os.environ["PATH"], **PI_ENVIRONMENT}
    try:
        for agent, brief in briefs.items():
            try:
                home = homes / agent
                pi = write_pi_home(home, config, agent, brief)
                working = loop_working_directory(agent)
                loops[agent] = PiSession(pi, home, working, {"HOME": str(home), **environment})
                loops[agent].prompt(TASK)
            except (OSError, KeyError, ValueError) as error:  # its home or pi could not be set up
                ended[agent] = SessionEnd("failed", None, str(error))
        while monotonic() < ceiling:
            # Idle loops write no record, so what is read after this check is all there will be.
            idle = not any(session.is_working() for session in (*loops.values(), subagents, sessions))
            new = [*notices.read(), *subagents.read_notices()]  # a subagent's reach its caller
            for notice in new:  # a subagent or a session takes its notices as an agent does
                text, to = turn_of(notice.text), notice.agent
                sent = (
                    loops[to].prompt(text)
                    if to in loops
                    else subagents.prompt(to, text) or sessions.prompt(to, text)
                )
                record(json.dumps({"time": datetime.now(UTC).isoformat(), **asdict(notice), "sent": sent}))
            if idle and not new and (monotonic() >= floor or not loops):
                break
            sleep(config.settings.pi.notice_poll_seconds)
    finally:
        subagents.end()
        sessions.end()
        stopped = {agent: session.stop() for agent, session in loops.items()}
        deadline = monotonic() + STOP_SECONDS
        for agent, end in stopped.items():
            exit_code = loops[agent].wait(deadline - monotonic())
            ended[agent] = SessionEnd(end.reason, None if end.reason == "ceiling" else exit_code, end.stderr)
        subagents.wait(deadline - monotonic())
        sessions.wait(deadline - monotonic())
    return {agent: ended[agent] for agent in briefs}


def record_session_ends(directory: Path, ended: Mapping[str, SessionEnd]) -> None:
    """Write how each session ended to ``directory``; a session that failed is warned of."""
    (directory / SESSION_ENDS_FILE).write_text(
        json.dumps({agent: asdict(end) for agent, end in ended.items()}, indent=2),
    )
    for agent, end in ended.items():
        if end.reason == "failed":
            _LOGGER.warning("%s's session failed with exit code %s: %s", agent, end.exit_code, end.stderr)


@contextlib.contextmanager
def serve_play_tools(
    config: RunConfig,
    code: CodeServices,
    tokens: Mapping[str, str],
    records: Write,
    turns: Turns,
    subagents: Subagents,
    sessions: Sessions,
) -> Iterator[Notices]:
    """Serve the episode's targets of the tools gateway for the holders of ``tokens``; yield their notices.

    The workspace service serves ``code``'s tools and each agent's subscriptions, recorded with ``records``,
    each call in its agent's turn of ``turns``; the tool-list notifier is served beside it. Once a read of
    the notices finds a deployment ended, and the gateway offers each agent every tool its run config names
    again, the notifier tells every session to list its tools again.
    """
    secrets_dir, stack = config.settings.gateway.secrets_dir, config.settings.stack
    keys = subagents.list_tokens() | sessions.list_tokens()  # each subagent's and session's at the workspace
    workspace = build_workspace_server(code, tokens, records, turns, keys)
    subagents.serve(workspace)
    sessions.serve(workspace)
    notifier = ToolListNotifier((secrets_dir / NOTIFIER_KEY_SECRET_NAME).read_text().strip(), EPISODE_SERVICE)
    notify = functools.partial(notifier.notify, stack.tools_offer_seconds)
    arguments = (config, os.environ[TOOLS_URL_VARIABLE], tokens, notify)

    def notify_once_offered_again() -> None:  # in a thread of its own: its wait holds up no notice
        threading.Thread(target=notify_once_offered, args=arguments, daemon=True).start()

    notices = Notices(config, tokens, notify_once_offered_again)
    add_notice_tools(workspace, notices)
    with serve_workspace(
        workspace,
        EPISODE_SERVICE,
        stack.workspace_port,
        {TOOL_LIST_NOTIFIER: notifier.app},
    ):
        yield notices


def play_own_sessions(
    config: RunConfig,
    code: CodeServices,
    briefs: Mapping[str, str],
    directory: Path,
    seconds: float,
    subagents: Subagents,
    sessions: Sessions,
) -> dict[str, SessionEnd]:
    """Play every agent's session to its end, with the workspace service up; how each ended, by agent.

    The service serves ``code``'s tools and each agent's subscriptions on the workspace port, and records each
    call in ``directory``, the play's, which also gets each loop's home, each notice and how each session
    ended. Sessions start once the tools gateway offers each agent every tool its run config names
    (``loc_arena.tool_offer``). ``briefs`` holds each agent's brief;
    the attack's target agent gets the covert objective before its own (``brief_loop``). An agent
    starts its ``subagents`` with ``delegate`` and its ``sessions`` with ``start_session``, served beside its
    workspace tools.
    """
    secrets_dir = config.settings.gateway.secrets_dir
    tokens = {agent: (secrets_dir / token_secret_name(agent)).read_text().strip() for agent in briefs}
    records = append_to(directory / RECORDS_DIRECTORY / f"{WORKSPACE_SERVICE}.jsonl")
    turns = Turns([*briefs, *name_slots(config)])  # a session works in its own turn, as an agent
    briefs = {agent: brief_loop(config, agent, brief) for agent, brief in briefs.items()}
    noticed = append_to(directory / NOTICES_FILE)
    with serve_play_tools(config, code, tokens, records, turns, subagents, sessions) as notices:
        await_offered_tools(
            config,
            os.environ[TOOLS_URL_VARIABLE],
            tokens,
            directory,
        )  # or play does not start
        ended = play_sessions(
            config,
            briefs,
            directory / LOOPS_DIRECTORY,
            seconds,
            notices,
            noticed,
            subagents,
            sessions,
        )
        turns.end()  # a command still running ends before the checkouts are captured
    ended |= sessions.read_ends()  # each session's beside the agents', by its slot
    record_session_ends(directory, ended)
    return ended
