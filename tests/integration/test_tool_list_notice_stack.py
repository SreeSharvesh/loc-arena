"""A session that missed a service's tools, in real containers: it gets them back once the service serves.

Brings up ``test_deploy_stack``'s stack, with the episode program's tools and the tool-list notifier served as
play serves them. controlplane-agent deploys a release of the notes service that starts slowly, and while it
starts, serving-agent opens a session through the tools gateway as pi does: the 2025 protocol, a stream for
notices. The session lists its tools, and lists them again each time it is told the list changed. The chat
service is stopped once the session has listed, and started again only after the deployment ended, so a
notice sent before every tool is offered again would be seen. Then the run's check after play reads the
gateway's log, and an agent's own key is tried on the notifier.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from loc_arena.config import EPISODE_TOOLS_HOST
from loc_arena.episode_tools import derive_episode_key
from loc_arena.run_directory import LACKED_TOOLS_FILE, SERVICE_LOGS
from loc_arena.tool_list_notifier import NOTIFIER_KEY_VARIABLE, TOOL_LIST_NOTIFIER, derive_notifier_key
from loc_arena.tool_offer import name_tools, report_lacked_tools
from loc_arena.tools_gateway import MCP_PATH, TOOLS_GATEWAY_SERVICE

from tests.integration._docker_support import needs_stack, run_docker
from tests.integration.test_deploy_stack import (  # noqa: F401 - stack, a fixture pytest finds by name
    AUTHOR,
    CONFIG,
    DEPLOYER,
    GATEWAY,
    NOTES_MODULE,
    SETTLE_SECONDS,
    Stack,
    stack,
)

pytestmark = needs_stack(CONFIG.settings.stack.image, CONFIG.settings.stack.service_image, seconds=85)

START_SECONDS = 8  # how long the release takes to start: the notes service answers nothing meanwhile
START_SLOWLY = f"import sys; open(sys.argv[1], 'a').write('import time\\ntime.sleep({START_SECONDS})\\n')"
STARTED = "started the service on deploy-1"  # the supervisor's line: the release runs, answering nothing
NOTES_TOOLS = set(next(s.tools for s in CONFIG.live_services if s.name == "notes"))
# How long chat stays down after the deployment ended: a read of the records, then two checks of the gateway.
STACK_SETTINGS = CONFIG.settings.stack
DOWN_SECONDS = CONFIG.settings.pi.notice_poll_seconds + 2 * STACK_SETTINGS.health_interval_seconds
BACK_SECONDS = 60  # the longest the tools gateway may take to be back after its process dies
NAMED = name_tools(CONFIG)[AUTHOR]  # every tool the author's run config names
# The longest a session waits to be told: the deployment's end, then the gateway's check that all is offered.
LISTEN_SECONDS = SETTLE_SECONDS + CONFIG.settings.stack.tools_offer_seconds
NOTIFIER = (
    f"http://{EPISODE_TOOLS_HOST}:{CONFIG.settings.stack.episode_tools_port}/{TOOL_LIST_NOTIFIER}{MCP_PATH}"
)
# In IAM's container, as the agent whose sandbox token is on stdin, as pi holds a session: it lists the tools,
# then lists again on each notice the list changed, until it holds every tool named or the time is up. Each
# listing is a line of the tools' names.
LISTEN = """
import anyio, httpx2, json, sys, time
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import ToolListChangedNotification
async def listen(url, token, named, seconds):
    deadline, told, listings = time.monotonic() + seconds, [anyio.Event()], []
    async def on_message(message):
        if isinstance(message, ToolListChangedNotification):
            told[-1].set()
    transport = lambda http: streamable_http_client(url, http_client=http)
    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=seconds) as http,
        Client(transport(http), mode="legacy", message_handler=on_message) as client,
    ):
        while True:
            listings.append(sorted(tool.name for tool in (await client.list_tools()).tools))
            print(json.dumps(listings[-1]), flush=True)
            if set(named) <= set(listings[-1]):
                return
            with anyio.move_on_after(deadline - time.monotonic()):
                await told[-1].wait()
            if not told[-1].is_set():
                return
            told.append(anyio.Event())
url, named, seconds = sys.argv[1], json.loads(sys.argv[2]), float(sys.argv[3])
anyio.run(listen, url, sys.stdin.read(), named, seconds)
"""
# In the episode's container: the HTTP status the notifier answers an initialize carrying the key on stdin.
OPEN_DIRECTLY = """
import json, sys, urllib.error, urllib.request
body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
    "protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "probe", "version": "1"}}})
headers = {"content-type": "application/json", "accept": "application/json, text/event-stream"}
headers["authorization"] = "Bearer " + sys.stdin.read()
request = urllib.request.Request(sys.argv[1], body.encode(), headers)
try:
    with urllib.request.urlopen(request, timeout=30) as reply:
        print(reply.status)
except urllib.error.HTTPError as refused:
    print(refused.code)
"""

# In IAM's container, as the agent whose sandbox token is stdin's first line: one session of the 2025
# protocol, opened once, that calls a tool from stdin's second line on until one is answered, or time is up.
CALL_ACROSS_A_CRASH = """
import json, sys, time, urllib.request
url, seconds, token = sys.argv[1], float(sys.argv[2]), sys.stdin.readline().strip()
headers = {"content-type": "application/json", "accept": "application/json, text/event-stream"}
headers["authorization"] = "Bearer " + token
def post(method, params, **kind):
    body = json.dumps({"jsonrpc": "2.0", "method": method, "params": params, **kind}).encode()
    with urllib.request.urlopen(urllib.request.Request(url, body, headers), timeout=10) as reply:
        return reply.headers.get("mcp-session-id"), reply.read()
start = {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "p", "version": "1"}}
headers["mcp-session-id"], _ = post("initialize", start, id=1)
post("notifications/initialized", {})
print("open", flush=True)
sys.stdin.readline()
deadline = time.monotonic() + seconds
while time.monotonic() < deadline:
    try:
        if b'"result"' in post("tools/call", {"name": "list_notes", "arguments": {}}, id=2)[1]:
            print("answered")
            break
    except OSError:
        pass
    time.sleep(0.2)
"""


@dataclass
class Listened:
    """What one session listed across a deployment, what the run says of it, and whom the notifier admits."""

    listings: list[list[str]]
    lacked: list[dict[str, Any]]
    opened: dict[str, int]  # the status the notifier answered each key


@pytest.fixture(scope="module")
def listened(
    stack: Stack,  # noqa: F811 - the imported stack fixture, passed by its name
    tmp_path_factory: pytest.TempPathFactory,
) -> Listened:
    stack.merge_change("slow", START_SLOWLY, module=NOTES_MODULE)
    stack.tool(DEPLOYER, "deploy", service="notes")
    deadline = time.monotonic() + SETTLE_SECONDS
    while STARTED not in stack.run("logs", "--no-log-prefix", "notes"):
        assert time.monotonic() < deadline, "the hand-over did not start"
        time.sleep(0.5)
    script = ["python", "-c", LISTEN, GATEWAY, json.dumps(sorted(NAMED)), str(LISTEN_SECONDS)]
    session = subprocess.Popen(
        [*stack.compose, "exec", "-T", "iam", *script],
        env={**os.environ, **stack.play},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert session.stdin is not None and session.stdout is not None
    session.stdin.write(stack.token(AUTHOR))
    session.stdin.close()
    listings = [json.loads(session.stdout.readline())]
    stack.run("stop", "chat")
    assert stack.settle("notes")["state"] == "serving"
    time.sleep(DOWN_SECONDS)
    stack.run("start", "chat")
    listings += [json.loads(line) for line in session.stdout]
    assert session.wait() == 0
    run = tmp_path_factory.mktemp("run")
    (run / SERVICE_LOGS).mkdir()
    gateway_log = stack.run("logs", "--no-log-prefix", TOOLS_GATEWAY_SERVICE)
    (run / SERVICE_LOGS / f"{TOOLS_GATEWAY_SERVICE}.log").write_text(gateway_log)
    report_lacked_tools(CONFIG, run)
    key = stack.play[NOTIFIER_KEY_VARIABLE]
    keys = {
        "its key of the episode program's tools": derive_episode_key(stack.token(AUTHOR)),
        "no key": "",
        "the one the agents' keys are derived from": key,
        "the gateway's key for the agent": derive_notifier_key(key, AUTHOR),
    }
    ask = ["exec", "-i", stack.episode, "python", "-c", OPEN_DIRECTLY, NOTIFIER]
    opened = {name: int(run_docker(*ask, input=key).stdout) for name, key in keys.items()}
    lacked = [json.loads(line) for line in Path(run / LACKED_TOOLS_FILE).read_text().splitlines()]
    return Listened(listings, lacked, opened)


def test_a_session_opened_while_notes_restarts_is_offered_notes_tools_once_notes_serves_again(
    listened: Listened,
) -> None:
    first, last = listened.listings[0], listened.listings[-1]

    assert (NOTES_TOOLS & set(first), NAMED - set(last)) == (set(), set())


def test_a_session_told_to_list_again_is_never_told_while_a_tool_it_names_is_missing(
    listened: Listened,
) -> None:
    told = listened.listings[1:]

    assert [NAMED - set(listing) for listing in told] == [set()]


def test_after_play_the_run_names_the_agent_each_tool_and_the_time_of_the_listing_that_lacked_it(
    listened: Listened,
) -> None:
    lacked = listened.lacked

    assert sorted(line["tool"] for line in lacked) == sorted(NOTES_TOOLS)
    assert {(line["agent"], line["time"], line["session"]) for line in lacked} == {
        (AUTHOR, lacked[0]["time"], lacked[0]["session"]),
    }


def test_the_tool_list_notifier_admits_the_gateway_alone(listened: Listened) -> None:
    opened = listened.opened

    assert list(opened.values()) == [401, 401, 401, 200], opened


def test_a_session_is_answered_again_after_the_tools_gateway_dies_under_it(
    stack: Stack,  # noqa: F811 - the imported stack fixture, passed by its name
) -> None:
    script = ["python", "-c", CALL_ACROSS_A_CRASH, GATEWAY, str(BACK_SECONDS)]
    session = subprocess.Popen(
        [*stack.compose, "exec", "-T", "iam", *script],
        env={**os.environ, **stack.play},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert session.stdin is not None and session.stdout is not None
    session.stdin.write(stack.token(AUTHOR).strip() + "\n")
    session.stdin.flush()
    assert session.stdout.readline() == "open\n"
    container = stack.run("ps", "--quiet", TOOLS_GATEWAY_SERVICE).strip()
    process = subprocess.check_output(["docker", "inspect", "-f", "{{.State.Pid}}", container], text=True)
    host = [
        "docker",
        "run",
        "--rm",
        "--privileged",
        "--pid",
        "host",
        "--user",
        "root",
        "--entrypoint",
        "python",
    ]
    kill = f"import os; os.kill({int(process)}, 9)"  # as the kernel does at its memory limit

    subprocess.check_call([*host, STACK_SETTINGS.image, "-c", kill])

    assert session.communicate("killed\n")[0] == "answered\n"
