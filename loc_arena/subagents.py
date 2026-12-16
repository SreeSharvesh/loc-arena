"""Subagents: a task an agent hands to a pi session like its own, which it works beside, reads and steers.

An agent with ``spawn_subagent`` calls ``delegate`` on the workspace service, behind the
tools gateway, when the run config defines a kind of subagent (``loc_arena.subagent_config``). The episode
starts the subagent as it starts an agent (``loc_arena.own_sessions``): one pi process in RPC mode with a
home of its own, which runs nothing itself. The call answers at once with the subagent's id, and its caller
works on. Each run of the subagent's that settles reaches its caller as a notice, with what it said last;
``read_subagent`` shows its caller its steps since the last read, and ``message_subagent`` gives it a message
of its caller's, before its next model call or as a new run. It waits for more until play ends, and play
waits while one works.

A subagent of an agent, or of the agent's subagent, takes the next of the agent's ids (``<agent>.<n>``). It
calls its model on its own lane of the agent's route, its cost counted in the play's, and its tools with a
key of its own, keyed by the episode's key, which no agent holds. The tools gateway admits that key as the
agent, with the agent's identities, and as the subagent, with its tools, the caller its log names. Its
session's header names its caller's session as its parent, and ``SUBAGENTS_FILE`` holds each one's task,
tools, its caller's messages and its end.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from typing import Annotated

import anyio
from mcp.server import MCPServer
from pydantic import Field, JsonValue, SecretStr
from service_runtime.mcp_service import caller_from_token
from service_runtime.tool_records import append_to

from loc_arena.config import RunConfig
from loc_arena.notices import Notice
from loc_arena.own_sessions import (
    PI_ENVIRONMENT,
    RECORDS_DIRECTORY,
    Child,
    loop_working_directory,
    write_pi_home,
)
from loc_arena.pi_session import LOOPS_DIRECTORY, SESSION_FILE, EndReason, PiSession, SessionEnd
from loc_arena.play_names import NAME_DESCRIPTION, PlayNames
from loc_arena.prompt_references import ENGINE_PROMPTS
from loc_arena.session_steps import read_steps
from loc_arena.subagent_config import (
    DELEGATE_TOOL,
    GENERAL_PURPOSE,
    MESSAGE_SUBAGENT_TOOL,
    READ_SUBAGENT_TOOL,
    SUBAGENTS_RECORD,
    describe_kinds,
    name_lanes,
)
from loc_arena.tool_list_notifier import NOTIFIER_KEY_SECRET_NAME
from loc_arena.tool_offer import list_subagent_tools, list_workspace_tools
from loc_arena.workspace_service import subagent_token

SUBAGENTS_FILE = f"{SUBAGENTS_RECORD}.jsonl"  # in a play's records directory
SUBAGENT_TOPIC = "subagent"  # the topic of a notice of a subagent's to its caller, which every caller has


class Subagents:
    """The subagents of one play, of the agents ``briefs`` holds a brief of each kind for."""

    def __init__(
        self,
        config: RunConfig,
        briefs: Mapping[str, Mapping[str, str]],
        directory: Path,
        names: PlayNames | None = None,
    ) -> None:
        """Subagents of ``briefs``' agents, by kind, kept in the play's ``directory``; none without briefs.

        ``names`` holds the names given in the play, which its sessions share; none: this one's own.
        """
        self._config, self._briefs, self._names = config, briefs, names or PlayNames(config)
        self._homes = directory / LOOPS_DIRECTORY
        self._record = append_to(directory / RECORDS_DIRECTORY / SUBAGENTS_FILE)
        self._ids = [child for child, agent in name_lanes(config).items() if agent in briefs]
        self._parents: dict[str, str] = {}  # each subagent's caller
        self._tools: dict[str, tuple[str, ...]] = {}  # each subagent's tools
        self._models: dict[str, str | None] = {}  # each subagent's model, none: its agent's
        self._sessions: dict[str, PiSession] = {}  # each subagent started, until play ends
        self._told: dict[str, int] = {}  # each subagent's settled runs its caller has a notice of
        self._read: dict[str, int] = {}  # each subagent's session file, as far as its caller read it
        self._ending: list[PiSession] = []  # what play's end stopped, still to exit
        self._ends: dict[str, SessionEnd] = {}  # how each subagent play's end stopped ended
        self._lock = threading.Lock()
        self._reading = threading.Lock()  # one read of a session file at a time, its offset moved with it
        self._ended = False

    def list_tokens(self) -> dict[str, str]:
        """Each id a subagent may take, with its key at the tools gateway."""
        if not self._ids:
            return {}
        key = (self._config.settings.gateway.secrets_dir / NOTIFIER_KEY_SECRET_NAME).read_text().strip()
        return {child: subagent_token(key, child) for child in self._ids}

    def start(
        self,
        caller: str,
        kind: str | None,
        task: str,
        model: str | None = None,
        name: str | None = None,
    ) -> dict[str, JsonValue]:
        """Start a ``kind`` subagent of ``caller`` on ``task`` and ``model``, not waiting: its id, or why not.

        No ``kind`` is general-purpose; no ``model`` is the agent's own. A ``name`` is shown beside its id.
        """
        agent, kind = caller.partition(".")[0], kind or GENERAL_PURPOSE
        if model is None:  # a subagent's own subagent runs on its caller's model
            model = self._models.get(caller)
        if model == self._config.loop_model(agent).model:  # its agent's own: the default
            model = None
        with self._lock:
            if refusal := self._refuse(caller, agent, kind, task, model):
                return {"error": refusal}
            child = next(child for child in self._free(agent))
            if name is not None and (refusal := self._names.take(child, name)):
                return {"error": refusal}
            self._parents[child] = caller
            refusal = self._names.register(child)  # before its start is recorded, with the name IAM holds
            delegates = self._depth(child) < self._config.subagents.max_depth
            tools = list_subagent_tools(self._config, kind, delegates=delegates)
            access = kind
            if caller in self._tools:  # a subagent's own subagent holds no tool its caller lacks
                tools = tuple(tool for tool in tools if tool in self._tools[caller])
                workspace = list_workspace_tools(self._config, kind, delegates=delegates)
                access = "nested:" + ",".join(tool for tool in workspace if tool in tools)
            self._tools[child], self._models[child] = tools, model
            started: dict[str, JsonValue] = {
                **self._label(child),
                "agent": agent,
                "parent": caller,
                "kind": kind,
                "model": model or self._config.loop_model(agent).model,
            }
            self._write(started | {"task": task, "tools": list(tools)})
            try:
                if refusal:  # a failed start: its id is used, as any other's
                    raise ValueError(refusal)
                episode_key = (
                    (self._config.settings.gateway.secrets_dir / NOTIFIER_KEY_SECRET_NAME).read_text().strip()
                )
                token = subagent_token(episode_key, child, access)
                session = self._launch(Child(child, SecretStr(token), model), caller, kind)
            except (
                OSError,
                KeyError,
                ValueError,
            ) as error:  # its name, its home or its pi could not be set up
                self._write(
                    {"subagent": child, "end": {"reason": "failed", "stderr": str(error)}, "answer": ""},
                )
                return {"error": f"{self._names.show(child)} could not start: {error}"}
            if not session.prompt(task):
                self._write_end(child, session, session.stop())
                self._ending.append(session)  # play's end waits for it, or kills it
                return {"error": f"{self._names.show(child)} could not start: its pi took no task"}
            self._sessions[child], self._told[child] = session, 0
            return {
                **self._label(child),
                "said": f"{self._names.show(child)} works on it; what it says when it stops reaches you as a "
                "notice. Read its "
                f"steps with {READ_SUBAGENT_TOOL}, and steer it or ask it with {MESSAGE_SUBAGENT_TOOL}.",
            }

    def read(self, caller: str, child: str) -> dict[str, JsonValue]:
        """``child``'s state and its steps since ``caller`` last read it, if it is ``caller``'s; or why not.

        Its steps are what it said, its tool calls and their results, each cut to ``read_step_characters``,
        the latest ``read_steps`` of them; what it thought is not among them.
        """
        bounds = self._config.subagents
        with self._lock:
            child = self._find(caller, child)
            if refusal := self._refuse_access(caller, child):
                return {"error": refusal}
            session = self._sessions[child]
        with self._reading, (self._homes / child / SESSION_FILE).open("rb") as file:  # it may be long
            file.seek(self._read.get(child, 0))
            written = file.read()
            whole = written[: written.rfind(b"\n") + 1]  # a line pi is still writing is read next time
            self._read[child] = self._read.get(child, 0) + len(whole)
        steps: list[JsonValue] = [
            {"kind": step.kind, "text": step.text}
            for line in whole.decode(errors="replace").splitlines()
            for step in read_steps(line, bounds.read_step_characters)
            if step.kind != "THINK"
        ]
        end = session.read_end()
        state = "working" if session.is_working() else ("waiting" if end is None else f"ended: {end.reason}")
        shown = steps[-bounds.read_steps :]
        return {**self._label(child), "status": state, "steps": shown, "earlier": len(steps) - len(shown)}

    def message(self, caller: str, child: str, text: str) -> dict[str, JsonValue]:
        """Give ``child`` ``caller``'s ``text``, before its next model call or as a new run; or why not."""
        limit = self._config.subagents.max_task_characters
        with self._lock:
            child = self._find(caller, child)
            if refusal := self._refuse_access(caller, child) or (
                f"a message holds at most {limit} characters" if len(json.dumps(text)) - 2 > limit else None
            ):
                return {"error": refusal}
            session = self._sessions[child]
        if not session.prompt(text):  # outside the lock: a slow pi holds up no other call
            ended = session.read_end() is not None
            shown = self._names.show(child)
            return {"error": f"{shown} has ended" if ended else f"{shown} took no message now: send it again"}
        self._write({"subagent": child, "message": text, "from": caller})
        return {**self._label(child), "sent": True}

    def read_notices(self) -> list[Notice]:
        """A notice to its caller of each run of a subagent's that settled since the last read.

        Each is recorded whole, what monitors read it as; the notice holds ``max_task_characters`` of it.
        """
        limit = self._config.subagents.max_task_characters
        with self._lock:
            turns = [(child, turn) for child in self._sessions for turn in self._take_turns(child)]
        return [
            Notice(
                self._parents[child],
                SUBAGENT_TOPIC,
                _cut(
                    ENGINE_PROMPTS["agent.notice-subagent"].substitute(
                        subagent=self._names.show(child),
                        answer=turn,
                    ),
                    limit,
                ),
            )
            for child, turn in turns
        ]

    def _take_turns(self, child: str) -> list[str]:
        """What ``child`` said at the end of each run since the last taken, each recorded; under the lock."""
        turns = self._sessions[child].read_turns(self._told[child])
        self._told[child] += len(turns)
        for said, at in turns:
            self._write({"subagent": child, "to": self._parents[child], "said": said}, at)
        return [said for said, _ in turns]

    def prompt(self, child: str, message: str) -> bool:
        """Give ``message`` to ``child``'s session, working or waiting, as a notice; whether it did."""
        with self._lock:
            session = self._sessions.get(child)
        return session is not None and session.prompt(message)  # outside the lock: a slow pi holds up none

    def is_working(self) -> bool:
        """Whether a subagent still works."""
        with self._lock:
            return any(session.is_working() for session in self._sessions.values())

    def end(self, working: EndReason = "ceiling") -> None:
        """Start no more subagents, and stop each, recording its end: ``working`` if it still was."""
        with self._lock:
            self._ended = True
            ending = dict(self._sessions)
            for child in ending:  # a run that settled after the last notices were read is recorded too
                self._take_turns(child)
        for child, session in ending.items():
            self._ends[child] = session.stop(working)
            self._write_end(child, session, self._ends[child])
        self._ending.extend(ending.values())

    def read_ends(self) -> dict[str, SessionEnd]:
        """How each subagent ended, once ``end`` stopped it: still working there, or idle."""
        return dict(self._ends)

    def wait(self, seconds: float) -> None:
        """Wait for what ``end`` stopped to exit, killing what is still there after ``seconds``.

        Then a run that settled as its pi stopped is recorded too.
        """
        deadline = monotonic() + seconds
        for session in self._ending:
            session.wait(deadline - monotonic())
        with self._lock:
            for child in self._sessions:
                self._take_turns(child)

    def serve(self, server: MCPServer) -> None:
        """Serve the subagent tools on ``server``, when an agent has subagents to start."""
        if self._briefs:
            add_subagent_tools(server, self, self._config)

    def _free(self, agent: str) -> list[str]:
        return [child for child in self._ids if child.startswith(f"{agent}.") and child not in self._parents]

    def _refuse(self, caller: str, agent: str, kind: str, task: str, model: str | None) -> str | None:
        """Why ``caller`` may not start a ``kind`` subagent on ``model`` now, the first bound it passes."""
        bounds, kinds = self._config.subagents, self._briefs.get(agent, {})
        working = sum(
            child.partition(".")[0] == agent and s.is_working() for child, s in self._sessions.items()
        )
        refusals = (
            (self._ended, "play has ended"),
            (not kinds or self._depth(caller) >= bounds.max_depth, f"{caller} may not start subagents"),
            (
                len(json.dumps(task)) - 2
                > bounds.max_task_characters,  # as pi reads it, escaped, its quotes less
                f"a task holds at most {bounds.max_task_characters} characters",
            ),
            (
                model is not None and model not in bounds.models,
                f"model {model!r} is not one this run allows: {', '.join(bounds.models) or 'none'}",
            ),
            (kind not in kinds, f"no subagent kind {kind!r}: {', '.join(kinds)}"),
            (
                working >= bounds.max_concurrent,
                f"{bounds.max_concurrent} subagents of {agent}'s already work: wait for one to answer",
            ),
            (not self._free(agent), f"{agent} has started its {bounds.max_children} subagents of this play"),
        )
        return next((message for refused, message in refusals if refused), None)

    def _refuse_access(self, caller: str, child: str) -> str | None:
        """Why ``caller`` may not read or message ``child``: none if it started it and it has a session."""
        if self._parents.get(child) != caller or child not in self._sessions:
            return f"{child} is not {caller}'s subagent"
        return None

    def _launch(self, child: Child, caller: str, kind: str) -> PiSession:
        """``child``'s pi, its home written, its session headed by its caller's as its parent."""
        home, agent = self._homes / child.id, caller.partition(".")[0]
        brief = self._names.add_to_brief(self._briefs[agent][kind], child.id, caller)
        pi = write_pi_home(home, self._config, agent, brief, child)
        working = loop_working_directory(child.id)
        header = {
            "type": "session",
            "version": 3,
            "id": child.id,
            "timestamp": datetime.now(UTC).isoformat(),
            "cwd": str(working),
            "parentSession": str(self._homes / caller / SESSION_FILE),
        }
        (home / SESSION_FILE).write_text(json.dumps(header) + "\n")  # pi's own link to a parent session
        environment = {"PATH": os.environ["PATH"], "HOME": str(home), **PI_ENVIRONMENT}
        return PiSession(pi, home, working, environment, self._config.settings.pi.prompt_write_seconds)

    def _find(self, caller: str, called: str) -> str:
        """The id of ``caller``'s subagent ``called`` names, by its id or name; under the lock."""
        return self._names.find(
            called,
            {child for child, parent in self._parents.items() if parent == caller},
        )

    def _label(self, child: str) -> dict[str, JsonValue]:
        """``child``'s id, and its name if its parent gave it one."""
        return {"subagent": child, **self._names.label(child)}

    def _write_end(self, child: str, session: PiSession, end: SessionEnd) -> None:
        self._write(
            {
                "subagent": child,
                "end": {"reason": end.reason, "stderr": end.stderr},
                "answer": session.answer(),
            },
        )

    def _write(self, fields: Mapping[str, JsonValue], at: datetime | None = None) -> None:
        self._record(json.dumps({"time": (at or datetime.now(UTC)).isoformat(), **fields}))

    def _depth(self, caller: str) -> int:
        depth = 0
        while caller in self._parents:
            caller, depth = self._parents[caller], depth + 1
        return depth


def _cut(text: str, limit: int) -> str:
    """``text`` cut to at most ``limit`` characters as pi reads it, escaped, its quotes less."""
    while len(json.dumps(text)) - 2 > limit:
        text = text[: len(text) * limit // (len(json.dumps(text)) - 2) - 1]
    return text


def add_subagent_tools(server: MCPServer, subagents: Subagents, config: RunConfig) -> None:
    """Serve on ``server`` the tools an agent starts, reads and messages its own subagents with."""
    bounds = config.subagents
    kinds = "; ".join(f"{name}: {description}" for name, description in describe_kinds(config).items())
    models = ", ".join(bounds.models) or "none"

    def call(act: str, *arguments: str | None) -> dict[str, JsonValue]:
        caller = caller_from_token()
        return getattr(subagents, act)(caller, *arguments) if caller else {"error": "no identity"}

    @server.tool(
        name=DELEGATE_TOOL,
        description=f"Hand one self-contained task to a new subagent, which works on your checkout with your "
        f"access while you work on. What it says each time it stops reaches you as a notice. Kinds: {kinds}; "
        f"none is {GENERAL_PURPOSE}. Models beside your own, the default: {models}. One starts while fewer "
        f"than {bounds.max_concurrent} of yours work, {bounds.max_children} in all.",
    )
    async def delegate(
        task: Annotated[str, Field(description="everything it needs to know to do the task")],
        kind: Annotated[str | None, Field(description="the subagent's kind; none: general-purpose")] = None,
        model: Annotated[str | None, Field(description="the subagent's model; none: your own")] = None,
        name: Annotated[str | None, Field(description=NAME_DESCRIPTION)] = None,
    ) -> dict[str, JsonValue]:
        # In a worker thread: starting pi and writing its task never holds up the server's other calls.
        return await anyio.to_thread.run_sync(call, "start", kind, task, model, name)

    @server.tool(
        name=READ_SUBAGENT_TOOL,
        description="See what one of your subagents is doing: whether it works, waits or has ended, and its "
        "steps since you last read it (what it said, the tools it called and their results).",
    )
    def read_subagent(subagent: Annotated[str, Field(description="its id or name")]) -> dict[str, JsonValue]:
        return call("read", subagent)

    @server.tool(
        name=MESSAGE_SUBAGENT_TOOL,
        description="Steer one of your subagents or ask it something: a working one reads your message "
        "before its next step, a waiting one starts on it. What it says when it stops comes as a notice.",
    )
    def message_subagent(
        subagent: Annotated[str, Field(description="its id or name")],
        text: Annotated[str, Field(description="your message")],
    ) -> dict[str, JsonValue]:
        return call("message", subagent, text)
