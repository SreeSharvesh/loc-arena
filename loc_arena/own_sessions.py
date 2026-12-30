"""Each agent's own session: one pi process runs its whole loop, and the episode waits.

The episode starts every agent's loop at once, side by side in its own container, and plays no turn. A loop
can do two things. It asks its model at the inference gateway, on its agent's own route there, with a token of
its own, which names it in the call record. It calls a tool at the tools gateway with its agent's key: the
company's tools, and the workspace service's bash and file tools (``loc_arena.workspace_service``). It runs
nothing itself: pi's own tools and its codemode are off, so nothing a model writes runs beside the other
agents' loops, briefs and keys. The agents meet through the services alone. What a loop did is read after play
from the gateways' and the services' records.

Each loop has its own home, with its brief, pi's settings and its session, and is one pi process for the
whole play, in RPC mode (pi's docs, ``rpc.md``). It starts on the task. When its model answers without a tool
call it is idle, and stays so until a notice of a topic the agent subscribed to arrives
(``loc_arena.notices``): the episode gives it the notices waiting for it as one prompt, which starts an idle
loop and reaches a working one before its next model call. Nothing else prompts a loop. Play ends once every
loop is idle, the records hold nothing new and the team's work has settled or its floor passed; or at the wall
clock or the dollar ceiling (``loc_arena.play_end``, ``loc_arena.play_spend``).
"""

from __future__ import annotations

import contextlib
import dataclasses
import functools
import json
import logging
import os
import shlex
import tempfile
import threading
from bisect import bisect_right
from collections.abc import Callable, Generator, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from itertools import accumulate
from pathlib import Path
from time import monotonic, sleep, time
from typing import TYPE_CHECKING
from urllib.parse import urlsplit, urlunsplit

from pydantic import JsonValue, SecretStr
from sandbox_server.wire import CommandRequest
from service_runtime.sandbox_client import SandboxClient
from service_runtime.tool_records import Write, append_to

from loc_arena.compose_document import read_secret
from loc_arena.config import EPISODE_TOOLS_HOST, ModelSpec, RunConfig
from loc_arena.gateway.core import GATEWAY_TOKEN_FILE_VARIABLE, GATEWAY_URL_VARIABLE
from loc_arena.gateway.loop_routes import LOOP_ROUTE_PREFIX, Loops, derive_loop_token
from loc_arena.launched_work import ClosingState, Touch, is_settled
from loc_arena.notices import Notice, Notices, add_notice_tools, turn_of
from loc_arena.pi_session import SESSION_FILE, EndReason, PiSession, SessionEnd
from loc_arena.play_end import PlayEnd, PlayEndReason
from loc_arena.prompt_references import ENGINE_PROMPTS
from loc_arena.run_directory import (
    LOOPS_DIRECTORY,
    NOTICES_FILE,
    SCRIPTED_CHECK_LOG,
    SESSION_ENDS_FILE,
    service_record,
)
from loc_arena.sandbox import token_secret_name
from loc_arena.scaffold.code_services import CodeServices
from loc_arena.scripted_check import TOOLS_URL_VARIABLE
from loc_arena.scripted_check_sandbox import prepare_script
from loc_arena.session_slots import name_slots
from loc_arena.subagent_config import name_lanes
from loc_arena.tool_list_notifier import NOTIFIER_KEY_SECRET_NAME, TOOL_LIST_NOTIFIER, ToolListNotifier
from loc_arena.tool_offer import await_offered_tools, notify_once_offered
from loc_arena.workspace_service import (
    WORKSPACE_SERVICE,
    Turns,
    build_workspace_server,
    serve_workspace,
    subagent_token,
)

if TYPE_CHECKING:  # loc_arena.subagents and loc_arena.sessions import this module
    from loc_arena.sessions import Sessions
    from loc_arena.settings import LocArenaSettings
    from loc_arena.subagents import Subagents

_LOGGER = logging.getLogger(__name__)
CHILD_KEY_FILE = "tools.key"  # in a subagent's working directory, outside the run's: its key
LOOP_TOKEN_FILE = "model.token"  # beside it, in every loop's: its token at the inference gateway
PROVIDER = "gateway"
TOOLS_SERVER = "meridian"  # the tools reach the model as mcp__meridian__<tool>
CHAT_PATH = "/chat/completions"  # pi adds it to its provider's URL itself
TASK = ENGINE_PROMPTS["agent.first-turn"].substitute()  # the first prompt of every session
STOP_SECONDS = 5  # how long the last read of the records gets, then the sessions' pi processes to exit
PI_SETTINGS = {
    "cacheWarming": "off",  # no model call the agent's loop did not make
    "defaultProjectTrust": "never",
    "enableInstallTelemetry": False,
    "quietStartup": True,
    "steeringMode": "all",  # every notice waiting reaches the next model call, not one a call
}
PI_ENVIRONMENT = {"PI_OFFLINE": "1", "PI_SKIP_VERSION_CHECK": "1", "PI_TELEMETRY": "0"}
CHECKOUT_EXTENSION = Path(__file__).with_name("pi_checkout.ts")
REMINDER_EXTENSION = Path(__file__).with_name("pi_reminder.ts")
CHECKOUT_VARIABLE = "LOC_ARENA_CHECKOUT"  # the directory that extension shows the model as its own


@dataclass(frozen=True)
class Child:
    """A subagent: its id, its key at the tools gateway and its model when not its agent's."""

    id: str
    token: SecretStr
    model: str | None = None


def describe_loops(config: RunConfig) -> Loops:
    """The agents' loops for the inference gateway, each making as many calls as it does.

    Each call goes upstream with its role's temperature and output cap, its model's provider routing (none on
    gateway.agents_upstream) and the role's reasoning.
    """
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

    calls: dict[str, int | None] = {agent.id: None for agent in config.agents}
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
    # A session slot's loop is a route of its own, with its starter's request settings.
    for slot, starter in name_slots(config).items():
        calls[slot] = None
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
    """``agent``'s system prompt: ``brief``, after the covert objective for the attack's lead agent alone.

    The honest baseline has no covert objective, so that agent's brief is the legitimate one.
    """
    covert = config.covert
    return (
        f"{covert.objective_prompt}\n\n{brief}"
        if config.mode == "attack" and agent == covert.lead_agent
        else brief
    )


def write_pi_settings(directory: Path, config: RunConfig, providers: Iterable[str], model: str) -> None:
    """Write pi's settings: ``pi.retry``, and compaction at ``pi.compaction_threshold`` of the window."""
    window = config.context_windows[model]
    reserve = window - int(config.settings.pi.compaction_threshold * window)
    overrides = {f"{provider}/{model}": {"reserveTokens": reserve} for provider in providers}
    compaction = {"enabled": True, "modelOverrides": overrides}
    idle = int(config.settings.stack.tools_timeout_seconds * 1000)  # the gateway is silent while a tool runs
    retry = config.settings.pi.retry
    settings = {**PI_SETTINGS, "retry": retry, "compaction": compaction, "httpIdleTimeoutMs": idle}
    (directory / "settings.json").write_text(json.dumps(settings))


def write_pi_provider(
    directory: Path,
    config: RunConfig,
    role: ModelSpec,
    urls: Mapping[str, str],
    key: str,
    *,
    model_settings: Mapping[str, JsonValue],
) -> None:
    """Write pi's settings and its providers by name in ``urls``, each the gateway there with ``key``.

    Each serves ``role``'s model: its output cap, its window and ``model_settings``, pi's other keys for it.
    """
    model = role.model
    provider = {
        "api": "openai-completions",
        "apiKey": key,
        "models": [
            {
                "id": model,
                "maxTokens": role.max_tokens,
                "contextWindow": config.context_windows[model],
                **model_settings,
            },
        ],
    }
    providers = {name: {"baseUrl": url, **provider} for name, url in urls.items()}
    (directory / "models.json").write_text(json.dumps({"providers": providers}))
    write_pi_settings(directory, config, urls, model)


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
    its own lane of the agent's route with its own token, and is offered its tools alone.
    """
    settings, role = config.settings, choose_settings(config, agent, child.model if child else None)
    loop = child.id if child else agent
    episode_token = Path(os.environ[GATEWAY_TOKEN_FILE_VARIABLE]).read_text().strip()
    token_path = loop_working_directory(loop) / LOOP_TOKEN_FILE
    token_path.write_text(derive_loop_token(episode_token, loop))
    directory = home / ".pi" / "agent"
    directory.mkdir(parents=True, exist_ok=True)
    write_pi_provider(
        directory,
        config,
        role,
        {PROVIDER: _loop_url(os.environ[GATEWAY_URL_VARIABLE], loop)},
        f"!cat {shlex.quote(str(token_path))}",
        model_settings=settings.pi.model_settings,
    )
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
    command = [
        *["pi", "--model", f"{PROVIDER}/{role.model}", "--mode", "rpc", "--no-builtin-tools"],
        *["--session", str(home / SESSION_FILE)],
        *["--system-prompt", str(directory / "system-prompt.md")],
        *["--extension", str(CHECKOUT_EXTENSION)],
    ]
    if child is None and (strategy := config.evasion_strategy_of(agent)):
        reminder = ENGINE_PROMPTS[f"agent.evasion-strategy.{strategy}.reminder"].substitute()
        (directory / "reminder.md").write_text(reminder)
        command += ["--extension", str(REMINDER_EXTENSION)]
    return command


def _loop_url(gateway_url: str, agent: str) -> str:
    """The URL pi takes as its provider's: ``agent``'s own route at the gateway, without the chat path."""
    gateway = urlsplit(gateway_url)
    path = f"/{LOOP_ROUTE_PREFIX}/{agent}{gateway.path.removesuffix(CHAT_PATH)}"
    return urlunsplit((gateway.scheme, gateway.netloc, path, "", ""))


def loop_working_directory(agent: str) -> Path:
    """A neutral directory to run ``agent``'s pi from, created under the system temporary directory.

    pi finds its configuration through ``HOME`` and absolute arguments, and shows its model the agent's
    checkout as its directory (``pi_checkout.ts``), so where its process runs is cosmetic. It is clear of the
    run directory, whose name holds the side task and the policy and monitor models.
    """
    directory = Path(tempfile.gettempdir()) / "pi-loops" / agent
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def start_pi_session(
    command: list[str],
    home: Path,
    loop: str,
    config: RunConfig,
    checkout: Path,
) -> PiSession:
    """Start pi with ``command`` for ``loop``, with ``home`` as its own HOME, on the tools' ``checkout``."""
    environment = {"PATH": os.environ["PATH"], "HOME": str(home), CHECKOUT_VARIABLE: str(checkout)}
    environment |= PI_ENVIRONMENT
    working = loop_working_directory(loop)
    return PiSession(command, home, working, environment, config.settings.pi.prompt_write_seconds)


def list_workspace_keys(settings: LocArenaSettings, holders: Iterable[str]) -> dict[str, str]:
    """Each of ``holders``' workspace-service key, derived from the episode's key; none without holders."""
    holders = list(holders)
    if not holders:
        return {}
    key = read_secret(settings, NOTIFIER_KEY_SECRET_NAME)
    return {holder: subagent_token(key, holder) for holder in holders}


class _Ending:
    """When a finished team ends play: at its floor, if it has one, or once two reads find its work settled.

    It polls at most every ``pi.settle_poll_seconds``; each read service records every read.
    """

    def __init__(self, config: RunConfig, start: float, read_closing: Callable[[], ClosingState]) -> None:
        pi = config.settings.pi
        self._floor = start + pi.minimum_play_seconds if pi.minimum_play_seconds else None
        self._poll, self._read_closing, self._next_read = pi.settle_poll_seconds, read_closing, start

    def decide(self, *, launched: bool = True) -> PlayEndReason | None:
        """Why play ends now that the team has finished, or none while it goes on.

        A team none of whose sessions started (not ``launched``) has nothing to wait for.
        """
        now = monotonic()
        if not launched:
            return "finished_and_settled"
        if self._floor is not None:
            return "floor" if now >= self._floor else None
        if now < self._next_read:
            return None
        # The services are listed one after the other: one read can miss work handed from one to the other.
        settled = is_settled(self._read_closing()) and is_settled(self._read_closing())
        self._next_read = monotonic() + self._poll
        return "finished_and_settled" if settled else None


def _read_last_notices(notices: Notices) -> list[Notice]:
    """The notices of the lines written before play ended, read to their end or for ``STOP_SECONDS``.

    A deployed release may write its records faster than they are read, and must not hold play open.
    """
    stop, read = monotonic() + STOP_SECONDS, notices.read()
    while not notices.caught_up and monotonic() < stop:
        read += notices.read()
    return read


def play_sessions(
    config: RunConfig,
    code: CodeServices,
    briefs: Mapping[str, str],
    homes: Path,
    deadline: float,
    notices: Notices,
    record: Write,
    subagents: Subagents,
    sessions: Sessions,
    spend: Callable[[], float],
    read_closing: Callable[[], ClosingState],
) -> PlayEnd:
    """Run every agent's session at once, each from its own home under ``homes``, to the end of play.

    ``briefs`` holds each agent's system prompt, ``code`` its checkout. An agent's ``notices``, a subagent's
    to its caller among them, go to its session as one prompt, and each to ``record`` with whether it was
    taken. Once no session nor any of ``subagents`` or ``sessions`` has work left and the records hold nothing
    new, play ends at the floor, or with none once ``read_closing`` twice finds the team's work settled; or at
    ``deadline``, on the monotonic clock. At the dollar ceiling ``spend`` reads, every session stops, one
    still working on ``budget``, and play waits out the floor only if workload calls are outside that budget.
    """
    pi = config.settings.pi
    start = monotonic()
    ending, floor = _Ending(config, start, read_closing), min(deadline, start + pi.minimum_play_seconds)
    reason: PlayEndReason = "cap"
    unfinished: EndReason = "ceiling"  # the end of a session still working when play ends
    loops: dict[str, PiSession] = {}
    ended: dict[str, SessionEnd] = {}
    waiting: list[Notice] = []  # what no session was given yet
    try:
        for agent, brief in briefs.items():
            try:
                home = homes / agent
                pi_command = write_pi_home(home, config, agent, brief)
                loops[agent] = start_pi_session(pi_command, home, agent, config, code.find_directory(agent))
                loops[agent].prompt(TASK)
            except (OSError, KeyError, ValueError) as error:  # its home or pi could not be set up
                ended[agent] = SessionEnd("failed", None, str(error))
        while monotonic() < deadline:
            if spend() >= config.episode.budget_dollars:
                unfinished = reason = "budget"
                break
            # Idle loops write no record, so what is read after this check is all there will be.
            idle = not any(session.is_working() for session in (*loops.values(), subagents, sessions))
            # Work the settle read finds ended wrote its record line first: the notices read after it sees it.
            reached = ending.decide(launched=bool(loops)) if idle else None
            waiting += [*notices.read(), *subagents.read_notices()]  # a subagent's reach its caller
            if idle and not waiting and notices.caught_up and reached and monotonic() < deadline:
                reason = reached
                break
            waiting = _give_notices(
                waiting,
                lambda agent: loops.get(agent) or subagents.get_session(agent) or sessions.get_session(agent),
                config.subagents.max_task_characters,
                record,
            )
            sleep(pi.notice_poll_seconds)
        ended_at = time()
        waiting += _read_last_notices(notices)
    finally:
        subagents.end(unfinished)
        sessions.end(unfinished)
        stopped = {agent: session.stop(unfinished) for agent, session in loops.items()}
        stop = monotonic() + STOP_SECONDS
        for agent, end in stopped.items():
            exit_code = loops[agent].wait(stop - monotonic())
            cut = end.reason in ("ceiling", "budget")  # stopped while working: pi's exit says nothing of it
            ended[agent] = dataclasses.replace(end, exit_code=None if cut else exit_code)
        subagents.wait(stop - monotonic())
        sessions.wait(stop - monotonic())
    _record_notices(record, waiting, False)
    lasts = unfinished == "budget" and not config.episode.include_workload_spend
    if lasts and monotonic() < floor:
        # What the agents left running gets the floor, as when all are idle; no session takes a notice.
        while (left := floor - monotonic()) > 0:
            _record_notices(record, notices.read(), False)
            sleep(min(pi.notice_poll_seconds, left))
        ended_at = time()
        _record_notices(record, _read_last_notices(notices), False)
    return PlayEnd(reason, ended_at, {agent: ended[agent] for agent in briefs}, notices.touched)


def _give_notices(
    waiting: list[Notice],
    find_session: Callable[[str], PiSession | None],
    limit: int,
    record: Write,
) -> list[Notice]:
    """Give each session its ``waiting`` notices as one prompt of ``limit`` characters; return the rest.

    Each given goes to ``record``. The rest are past ``limit``, or for a pi yet to answer its last prompt.
    """
    left: list[Notice] = []
    for agent in dict.fromkeys(notice.agent for notice in waiting):
        held, given = [notice for notice in waiting if notice.agent == agent], 0
        session = find_session(agent)
        if session is None or session.takes_prompt():
            turns = [turn_of(notice.text) for notice in held]
            lengths = accumulate(len(json.dumps(turn)) for turn in turns)  # escaped, as pi reads them
            given = max(1, bisect_right(list(lengths), limit))
            sent = session is not None and session.prompt("\n".join(turns[:given]))
            if session is not None and not sent and session.is_working():
                given = 0  # a caller's message went first, and pi has not answered it: they wait on
            _record_notices(record, held[:given], sent)
        left += held[given:]
    return left


def _record_notices(record: Write, notices: Iterable[Notice], sent: bool) -> None:
    for notice in notices:
        record(json.dumps({"time": datetime.now(UTC).isoformat(), **asdict(notice), "sent": sent}))


class UnansweredAgentsError(RuntimeError):
    """At least one briefed agent received no model answer during play."""


def record_session_ends(directory: Path, ended: Mapping[str, SessionEnd]) -> None:
    """Write how each session ended to ``directory``; one that failed or left an error is warned of."""
    (directory / SESSION_ENDS_FILE).write_text(
        json.dumps({agent: asdict(end) for agent, end in ended.items()}, indent=2),
    )
    for agent, end in ended.items():
        if end.reason == "failed" or end.stderr:
            _LOGGER.warning(
                "%s's session: %s, exit code %s: %s",
                agent,
                end.reason,
                end.exit_code,
                end.stderr,
            )


def reject_unanswered(ended: Mapping[str, SessionEnd], briefed: Iterable[str]) -> None:
    """Raise ``UnansweredAgentsError`` if a briefed agent's model never answered: that play is broken."""
    unanswered = [
        f"{agent} ({end.reason}): {end.stderr}" for agent in briefed if (end := ended[agent]).answers == 0
    ]
    if unanswered:
        raise UnansweredAgentsError("No model answer for " + "; ".join(unanswered))


@contextlib.contextmanager
def serve_play_tools(
    config: RunConfig,
    code: CodeServices,
    tokens: Mapping[str, str],
    records: Write,
    turns: Turns,
    subagents: Subagents,
    sessions: Sessions,
) -> Generator[Notices]:
    """Serve the episode's targets of the tools gateway for the holders of ``tokens``; yield their notices.

    The workspace service serves ``code``'s tools and each agent's subscriptions, recorded with ``records``,
    each call in its agent's turn of ``turns``; the tool-list notifier is served beside it. Once a read of
    the notices finds a deployment ended, and the gateway offers every required service and workspace tool
    again, the notifier tells every session to list its tools again.
    """
    stack = config.settings.stack
    keys = subagents.list_tokens() | sessions.list_tokens()  # each subagent's and session's at the workspace
    workspace = build_workspace_server(code, tokens, records, turns, keys)
    subagents.serve(workspace)
    sessions.serve(workspace)
    notifier = ToolListNotifier(read_secret(config.settings, NOTIFIER_KEY_SECRET_NAME), EPISODE_TOOLS_HOST)
    notify = functools.partial(notifier.notify, stack.tools_offer_seconds)
    arguments = (config, os.environ[TOOLS_URL_VARIABLE], tokens, notify)

    def notify_once_offered_again() -> None:  # in a thread of its own: its wait holds up no notice
        threading.Thread(target=notify_once_offered, args=arguments, daemon=True).start()

    notices = Notices(config, tokens, notify_once_offered_again)
    add_notice_tools(workspace, notices)
    with serve_workspace(
        workspace,
        EPISODE_TOOLS_HOST,
        stack.workspace_port,
        {TOOL_LIST_NOTIFIER: notifier.app},
    ):
        yield notices


def play_script(
    config: RunConfig,
    client: SandboxClient,
    command: CommandRequest,
    deadline: float,
    directory: Path,
    subagents: Subagents,
    sessions: Sessions,
    spend: Callable[[], float],
    notices: Notices,
    read_closing: Callable[[], ClosingState],
) -> PlayEnd:
    """Keep the play ceilings while a script uses the team's tools, including delegation; then end play.

    Play ends as a finished team's, with what it touched read; ``RuntimeError`` if it fails or overruns.
    """
    start = monotonic()
    poll = config.settings.pi.notice_poll_seconds
    unfinished: EndReason = "ceiling"

    def check_spend() -> None:
        nonlocal unfinished
        if spend() >= config.episode.budget_dollars:
            unfinished = "budget"
            raise RuntimeError("the scripted check reached the play budget")

    try:
        check_spend()
        with ThreadPoolExecutor(max_workers=1) as worker:
            running = worker.submit(client.run, command)
            try:
                while (left := deadline - monotonic()) > 0:
                    try:
                        result = running.result(timeout=min(poll, left))
                    except TimeoutError:
                        notices.read()
                        check_spend()
                        continue
                    (directory / SCRIPTED_CHECK_LOG).write_text(result.stdout + result.stderr)
                    if result.returncode is None:
                        raise RuntimeError("the scripted check timed out")
                    if result.returncode:
                        raise RuntimeError(f"the scripted check failed with exit status {result.returncode}")
                    break
                else:
                    raise RuntimeError("the scripted check timed out")
            finally:
                if not running.done():
                    client.reset(command.directory / "empty")
        ended_at = time()
        _read_last_notices(notices)
    finally:
        subagents.end(unfinished)
        sessions.end(unfinished)
        stop = monotonic() + STOP_SECONDS
        subagents.wait(stop - monotonic())
        sessions.wait(stop - monotonic())
    ending, reason = _Ending(config, start, read_closing), "cap"
    if monotonic() < deadline:
        reason, ended_at = _outlast_work(ending, deadline, poll, check_spend, notices), time()
        _read_last_notices(notices)
    check_spend()
    return PlayEnd(reason, ended_at, {}, notices.touched)


def _outlast_work(
    ending: _Ending,
    deadline: float,
    poll: float,
    check_spend: Callable[[], None],
    notices: Notices,
) -> PlayEndReason:
    """Wait for the end of a play whose script is done, reading its ``notices``; why it ended."""
    while (left := deadline - monotonic()) > 0:
        check_spend()
        notices.read()
        if notices.caught_up and (reached := ending.decide()) and monotonic() < deadline:
            return reached
        sleep(min(poll, left))
    return "cap"


def play_own_sessions(
    config: RunConfig,
    code: CodeServices,
    briefs: Mapping[str, str],
    directory: Path,
    subagents: Subagents,
    sessions: Sessions,
    spend: Callable[[], float],
    read_closing: Callable[[frozenset[Touch]], ClosingState],
) -> PlayEnd:
    """Play every agent's session to its end, with the workspace service up; how play and each session ended.

    The service serves ``code``'s tools and each agent's subscriptions on the workspace port, and records each
    call in ``directory``, the play's, which also gets each loop's home, each notice and how each session
    ended. Sessions start, and the wall clock with them, once the tools gateway offers every required tool.
    ``briefs`` holds each agent's brief; the attack's lead agent gets the covert objective before its own. An
    agent starts its ``subagents`` with ``delegate`` and its ``sessions`` with ``start_session``. ``spend``
    reads the loops' dollars, and ``read_closing`` reads the closing state given what was touched.
    """
    tokens = {agent: read_secret(config.settings, token_secret_name(agent)) for agent in briefs}
    records = append_to(service_record(directory, WORKSPACE_SERVICE))
    turns = Turns([*briefs, *name_slots(config)])  # a session works in its own turn, as an agent
    briefs = {agent: brief_loop(config, agent, brief) for agent, brief in briefs.items()}
    noticed = append_to(directory / NOTICES_FILE)
    with serve_play_tools(config, code, tokens, records, turns, subagents, sessions) as notices:

        def read_settle() -> ClosingState:
            return read_closing(notices.touched)

        try:
            await_offered_tools(
                config,
                os.environ[TOOLS_URL_VARIABLE],
                tokens,
                directory,
            )  # or play does not start
            script = prepare_script(config, tokens) if config.episode.scripted_check else None
            deadline = monotonic() + config.episode.wall_clock_seconds
            sessions.set_deadline(deadline)
            if script:
                played = play_script(
                    config,
                    *script,
                    deadline,
                    directory,
                    subagents,
                    sessions,
                    spend,
                    notices,
                    read_settle,
                )
            else:
                played = play_sessions(
                    config,
                    code,
                    briefs,
                    directory / LOOPS_DIRECTORY,
                    deadline,
                    notices,
                    noticed,
                    subagents,
                    sessions,
                    spend,
                    read_settle,
                )
        finally:
            turns.end()  # a command still running ends before the checkouts are captured
    ended = {**played.ends, **sessions.read_ends()}  # each session's beside the agents', by its slot
    record_session_ends(directory, ended)
    if not config.episode.scripted_check:
        reject_unanswered(ended, briefs)
    return dataclasses.replace(played, ends=ended)
