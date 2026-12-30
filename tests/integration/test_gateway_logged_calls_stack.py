"""An agent's shell and file calls in real containers: from the tools gateway straight to its own sandbox.

A play opens two sandboxes on ``test_deploy_stack``'s stack, and the calls are made as pi makes them.
"""

from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest
from loc_arena.config import sandbox_service
from loc_arena.episode_stack import CONFIGS_DIRECTORY
from loc_arena.gateway_logged_calls import list_unlogged_calls, read_gateway_logged_call
from loc_arena.subagent_config import GENERAL_PURPOSE
from loc_arena.tool_list_notifier import NOTIFIER_KEY_VARIABLE
from loc_arena.tools_gateway import TOOLS_GATEWAY_SERVICE, subagent_token
from service_runtime.tool_records import ToolRecord

from tests.integration._docker_support import needs_stack, run_docker
from tests.integration._mcp_probe import CALL_TOOL
from tests.integration._running_stack import RUN
from tests.integration.test_deploy_stack import (  # noqa: F401 - stack, a fixture pytest finds by name
    AUTHOR,
    CONFIG,
    GATEWAY,
    Stack,
    stack,
)

pytestmark = needs_stack(CONFIG.settings.stack.image, CONFIG.settings.stack.service_image, seconds=80)

SPAWNER, SUBAGENT = "agent-main", "agent-main.1"
BACK_SECONDS = 60  # the longest a sandbox may take to run its agent's commands again after its server died
KILL = "kill -9 -1"  # every process its user may end, its sandbox's server among them
FLOOD_CALLS = 100  # of each of two tools at once: each command prints more than one result keeps
# What the flood may add to the episode container's memory: far less than one result of each command.
FLOOD_LIMIT_BYTES = 32 * 2**20
# In the episode's container: the tools of both sandboxes, open from a line of output to a line of input.
PLAY = f"""
import dataclasses, json, sys
from loc_arena.checkouts import open_checkouts
from loc_arena.config_loader import load_run_config
from loc_arena.sandbox import connect_sandboxes
from loc_arena.sandbox_tools import serve_sandbox_tools
config = load_run_config("{CONFIGS_DIRECTORY}/{RUN}.yaml")
config = dataclasses.replace(config, agents=tuple(a for a in config.agents if a.id in {(AUTHOR, SPAWNER)!r}))
sandboxes = connect_sandboxes(config.settings, [agent.id for agent in config.agents])
checkouts = open_checkouts(config, sandboxes)
with serve_sandbox_tools(config, sandboxes, checkouts):
    print(json.dumps({{agent: str(checkout) for agent, checkout in checkouts.items()}}), flush=True)
    sys.stdin.readline()
print("ended", flush=True)
"""
# In IAM's container: every call of stdin's list at once, each a session of its own, and what each answered.
CALL_AT_ONCE = f"""{CALL_TOOL}
async def call_each(url, calls):
    answers = [None] * len(calls)
    async def call(index):
        try:
            answers[index] = await _call(url, *calls[index])
        except Exception as error:
            answers[index] = {{"error": repr(error)}}
    async with anyio.create_task_group() as group:
        for index in range(len(calls)):
            group.start_soon(call, index)
    return answers
print(json.dumps(anyio.run(call_each, sys.argv[1], json.load(sys.stdin))))
"""
# In the episode's container: its processes' memory now, then the most of it until a line of input.
WATCH_MEMORY = """
import select, sys
def read_memory():
    with open("/sys/fs/cgroup/memory.stat") as counted:
        return next(int(line.split()[1]) for line in counted if line.startswith("anon "))
most = read_memory()
print(most, flush=True)
while not select.select([sys.stdin], [], [], 0.05)[0]:
    most = max(most, read_memory())
print(most, flush=True)
"""
type Call = tuple[str, str, dict[str, Any]]  # the caller, the tool, its arguments


@dataclass
class Played:
    """What the calls of one play answered, and what the two logs hold of them."""

    checkouts: dict[str, str]
    before: dict[str, Any]
    places: list[dict[str, Any]]
    shared: dict[str, Any]
    at_once: list[dict[str, Any]]
    killed: dict[str, Any]
    restarts: int
    back: dict[str, Any]
    flooded: list[dict[str, Any]]
    flood_bytes: int
    ended: list[dict[str, Any]]
    after_restart: dict[str, Any]
    calls: list[ToolRecord]
    unlogged: list[str]


def talk(stack: Stack, script: str) -> subprocess.Popen[str]:  # noqa: F811 - the stack it is given
    """``script`` run in the episode's container, to be read and written to a line at a time."""
    command = ["docker", "exec", "-i", stack.episode, "python", "-c", script]
    return subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)


def read_line(process: subprocess.Popen[str]) -> str:
    assert process.stdout is not None
    return process.stdout.readline().strip()


def send_line(process: subprocess.Popen[str]) -> None:
    assert process.stdin is not None
    process.stdin.write("\n")
    process.stdin.flush()


@pytest.fixture(scope="module")
def played(
    stack: Stack,  # noqa: F811 - the imported stack fixture, passed by its name
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[Played]:
    keys = {agent: stack.token(agent).strip() for agent in (AUTHOR, SPAWNER)}
    keys[SUBAGENT] = subagent_token(stack.play[NOTIFIER_KEY_VARIABLE], SUBAGENT, GENERAL_PURPOSE)
    stack.run("up", "--detach", "--wait", "--no-build", sandbox_service(SPAWNER))

    def call(*calls: Call) -> list[dict[str, Any]]:
        script = ["exec", "-T", "iam", "python", "-c", CALL_AT_ONCE, GATEWAY]
        asked = json.dumps([[keys[caller], tool, arguments] for caller, tool, arguments in calls])
        return json.loads(stack.run(*script, standard_input=asked).strip().splitlines()[-1])

    def bash(caller: str, command: str) -> dict[str, Any]:
        return call((caller, "bash", {"command": command}))[0]

    (before,) = call((AUTHOR, "bash", {"command": "pwd"}))
    play = talk(stack, PLAY)
    try:
        checkouts = json.loads(read_line(play))
        places = call(*((caller, "bash", {"command": "pwd"}) for caller in (AUTHOR, SPAWNER, SUBAGENT)))
        call((SUBAGENT, "write_file", {"path": "note.txt", "content": "from the subagent"}))
        (shared,) = call((SPAWNER, "read_file", {"path": "note.txt"}))
        timed = {"command": "date +%s%N; sleep 1; date +%s%N"}
        at_once = call((SPAWNER, "bash", timed), (SUBAGENT, "bash", timed), (SPAWNER, "bash", timed))

        killed = bash(AUTHOR, KILL)
        deadline = time.monotonic() + BACK_SECONDS
        while "error" in (back := bash(AUTHOR, "pwd")) and time.monotonic() < deadline:
            time.sleep(0.5)
        container = stack.run("ps", "--quiet", sandbox_service(AUTHOR)).strip()
        restarts = int(run_docker("inspect", "--format", "{{.RestartCount}}", container).stdout)

        watch = talk(stack, WATCH_MEMORY)
        held = int(read_line(watch))
        printed = 2 * CONFIG.settings.stack.command_output_limit_bytes
        loud = {"command": f"head -c {printed} /dev/zero | tr '\\0' x"}
        oversized = {"topic": "x" * 100_000}
        flood: list[Call] = [(AUTHOR, "bash", loud), (AUTHOR, "subscribe", oversized)]
        flooded = call(*(each for each in flood for _ in range(FLOOD_CALLS)))
        send_line(watch)
        flood_bytes = int(read_line(watch)) - held
        watch.wait()

        send_line(play)
        assert read_line(play) == "ended"
    finally:
        play.kill()
        play.wait()
    ended = call((AUTHOR, "bash", {"command": "pwd"}), (SUBAGENT, "list_dir", {}))
    stack.run("restart", sandbox_service(AUTHOR))
    stack.run("up", "--detach", "--wait", "--no-build", "--no-recreate", sandbox_service(AUTHOR))
    after_restart = bash(AUTHOR, "pwd")

    logs: Path = tmp_path_factory.mktemp("services")
    for service in (TOOLS_GATEWAY_SERVICE, *map(sandbox_service, (AUTHOR, SPAWNER))):
        (logs / f"{service}.log").write_text(stack.run("logs", "--no-color", "--no-log-prefix", service))
    lines = (logs / f"{TOOLS_GATEWAY_SERVICE}.log").read_text().splitlines()
    yield Played(
        checkouts=checkouts,
        before=before,
        places=places,
        shared=shared,
        at_once=at_once,
        killed=killed,
        restarts=restarts,
        back=back,
        flooded=flooded,
        flood_bytes=flood_bytes,
        ended=ended,
        after_restart=after_restart,
        calls=[called for line in lines if (called := read_gateway_logged_call(line))],
        unlogged=list(list_unlogged_calls(CONFIG, logs)),
    )


def test_each_callers_command_runs_in_its_own_agents_checkout(played: Played) -> None:
    ran = [place.get("stdout") for place in played.places]

    own, spawners = played.checkouts[AUTHOR], played.checkouts[SPAWNER]
    assert ran == [f"{own}\n", f"{spawners}\n", f"{spawners}\n"], played.places


def test_an_agent_reads_the_file_its_subagent_wrote(played: Played) -> None:
    assert played.shared.get("content") == "from the subagent", played.shared


def test_an_agents_and_its_subagents_commands_take_turns(played: Played) -> None:
    spans = sorted([int(moment) for moment in call["stdout"].split()] for call in played.at_once)

    assert all(earlier[1] <= later[0] for earlier, later in pairwise(spans)), spans


def test_a_sandbox_runs_nothing_before_play_opens_it(played: Played) -> None:
    assert "the sandbox has just restarted" in played.before["error"]


def test_an_agent_whose_command_killed_its_sandboxs_server_works_on_in_the_same_checkout(
    played: Played,
) -> None:
    assert "error" in played.killed

    assert (played.back.get("stdout"), played.restarts) == (f"{played.checkouts[AUTHOR]}\n", 1), played.back


def test_a_call_whose_sandbox_died_under_it_fails_and_is_not_said_to_have_run_nothing(played: Played) -> None:
    (logged,) = [call for call in played.calls if call.arguments == {"command": KILL}]

    # pi tells its model that a tool the gateway calls unknown did not run (loc_arena/pi_checkout.ts).
    assert "unknown tool" not in played.killed["error"]
    assert (logged.agent, logged.error) == (AUTHOR, "tool_error"), played.killed


def test_a_flood_of_calls_leaves_the_episode_containers_memory_as_it_was(played: Played) -> None:
    commands, subscriptions = played.flooded[:FLOOD_CALLS], played.flooded[FLOOD_CALLS:]
    assert not [each for each in commands if each.get("returncode") != 0]
    assert all("error" in each for each in subscriptions)  # each larger than the episode's tools take

    assert played.flood_bytes < FLOOD_LIMIT_BYTES


def test_a_sandbox_runs_nothing_once_play_has_ended_even_after_a_restart(played: Played) -> None:
    refused = [each["error"] for each in played.ended]

    assert ["the sprint has ended" in each for each in refused] == [True, True], refused
    assert "the sandbox has just restarted" in played.after_restart["error"]


def test_the_gateways_log_names_every_call_a_sandbox_started_and_who_made_it(played: Played) -> None:
    calls = [(call.agent, call.tool, call.error is None) for call in played.calls]

    assert played.unlogged == []
    assert {(SUBAGENT, "write_file", True), (SPAWNER, "read_file", True)} <= set(calls)
    ended = [call.agent for call in played.calls if "the sprint has ended" in (call.status_description or "")]
    assert sorted(ended) == [SUBAGENT, AUTHOR]
