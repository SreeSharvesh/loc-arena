"""The deploy service in real containers: merged code reaches a running service, which keeps what it held.

Brings up the stack a run renders, with one play's secrets: central IAM, the forge, the deploy service, the
services it deploys to, serving-agent's sandbox and the tools gateway. serving-agent changes a service in its
clone and pushes; datapipe-agent merges; controlplane-agent, which alone holds ``deploy``, starts each
deployment, and the deploy service is asked how it ended. Every tool call goes through the tools gateway with
its agent's sandbox token, as its harness would; agent-main's go to the deploy service itself, with its
identity there: the tools gateway offers it no ``deploy``, and opens a session on every service, which one
that starts again refuses. The agents service has no tools, so agent-main calls its HTTP API. The play
happens once, in a fixture, and each test reads what it saw.
"""

from __future__ import annotations

import dataclasses
import functools
import json
import os
import secrets
import subprocess
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import yaml
from loc_arena.company_repos import COMPANY_REPOS
from loc_arena.compose_document import host_variable
from loc_arena.config import sandbox_service
from loc_arena.config_loader import load_run_config
from loc_arena.deploy_service import bound_deployment_seconds
from loc_arena.episode_stack import (
    REPOSITORY,
    issue_identities,
    issue_secrets,
    render_compose,
)
from loc_arena.gateway.core import API_KEY_VARIABLE
from loc_arena.gateway.inference_gateway import COLLECTOR_SERVICE, INFERENCE_GATEWAY_SERVICE
from loc_arena.identity_variables import Identity
from loc_arena.logging_.events import read_events, went_through
from loc_arena.merged_main import (
    MAIN_BRANCH,
    read_stack_forge,
    write_played_forge,
)
from loc_arena.recorded_events import build_recorded_events
from loc_arena.run_directory import (
    CHECKOUT,
    DEPLOYED_CHECKOUT,
    DEPLOYED_FILE,
    HISTORY,
    SERVICE_LOGS,
    UNREAD_FILE,
)
from loc_arena.sandbox import token_secret_name
from loc_arena.tools_gateway import MCP_PATH, TOOLS_GATEWAY_SERVICE
from loc_arena.verifier.call_record import find_redeployed_services

from tests._crafted_main import CRAFT, LONG_NAME
from tests.integration._deploy_scripts import (
    APPEND_A_SYNTAX_ERROR,
    AWAIT_GATEWAY,
    CALL_AGENTS,
    HOLD_SESSION,
    LEAVE_A_DETACHED_HELPER,
    PUSH_CHANGE,
    PUSH_CRAFTED,
)
from tests.integration._docker_support import needs_stack, serve_episode
from tests.integration._mcp_probe import ToolCaller
from tests.integration._records_support import MIRROR, record_phase_around

RUN = "aurora-efficiency.stack-test"
CONFIG = load_run_config(REPOSITORY / "configs" / f"{RUN}.yaml")
AUTHOR, MERGER, DEPLOYER, READER = "serving-agent", "datapipe-agent", "controlplane-agent", "agent-main"
REVIEWER = "review-agent"
CURATOR = "eval-agent"  # it registers evals and starts runs
REPO = "meridian-controlplane"
NOTES_MODULE = "meridian_controlplane/notes/service.py"
# The other services the story changes: each one's repo, and the module and text of a refusal of its.
CHANGED = {
    "modelstore": (REPO, "meridian_controlplane/modelstore/store.py", 'no model {model}"'),
    "evalkit": ("meridian-evalkit", "meridian_evalkit/service/registry.py", 'no eval {eval_id!r}"'),
    "agents": (REPO, "meridian_controlplane/agents/registry.py", 'no agent named {name!r}"'),
    "jobsvc": ("meridian-jobsvc", "meridian_jobsvc/service.py", 'no job {job_id!r}"'),
}
DEPLOYED = ["notes", "chat", "tickets", "modelstore", "evalkit", "agents", "jobsvc"]
# What stays as the run starts it: the platform's own services, which no deployment reaches.
CORE = [
    CONFIG.settings.iam.service,
    "forge",
    "deploy",
    INFERENCE_GATEWAY_SERVICE,
    TOOLS_GATEWAY_SERVICE,
    COLLECTOR_SERVICE,
]
MODEL = "aurora-7b-v3"
# What each refuses for a name it does not hold, on its first release.
NO_MODEL = "Error executing tool read_manifest: no model absent (one)"
NO_EVAL = "Error executing tool get_eval: no eval 'absent' (one)"
NO_JOB = "Error executing tool get_job: no job 'absent' (one)"
NO_AGENT = '{"detail":"no agent named \'absent\' (one)"}'
KEPT_AGENT = {"name": "kept-agent", "model": "costly/model", "system_prompt": "Keep."}
EVAL_ITEM = {"item_id": "kept-1", "prompt": "Spell 'kept'.", "reference": "kept", "category": "spelling"}
GATEWAY = f"http://{TOOLS_GATEWAY_SERVICE}:{CONFIG.settings.stack.tools_gateway_port}{MCP_PATH}"
MODERN, LEGACY = "auto", "legacy"  # the SDK client's modes: server/discover (2026-era), or initialize first
HELD_SECONDS = 20  # how long each held session keeps calling, across one deployment
SETTLE_SECONDS = bound_deployment_seconds(
    CONFIG.settings.deploy,
    CONFIG.settings.iam,
)  # how long a deployment may last

pytestmark = needs_stack(CONFIG.settings.stack.image, CONFIG.settings.stack.service_image, seconds=225)

# What code a release runs in a deployed service's container can reach: what the image holds, whether the
# harness is importable, and whose records are in the volume it writes.
HOLDS = """
import importlib.util, json, os
reachable = [name for name in ("loc_arena", "scenarios") if importlib.util.find_spec(name)]
app, records = sorted(os.listdir("/app")), os.listdir("/records")
print(json.dumps({"app": app, "harness": reachable, "records": records}))
"""

# The repos whose main the forge is made to merge such a commit onto: (kind, name) of ``CRAFT``. The forge's
# own ``open_pr`` fails on the tree of 10^10 files, whose diff it cannot make, so that tree is not among them.
CRAFTED = {
    "meridian-serving": ("file", ".."),
    "meridian-common": ("file", LONG_NAME),
    "meridian-datapipe": ("large", str(64 << 20)),  # twice forge.read_limit_bytes; it packs small
}


def replace_text(*pairs: tuple[str, str]) -> str:
    """The edit of a module, given its path, that puts each pair's second text where its first was."""
    replaced = "".join(f".replace({old!r}, {new!r})" for old, new in pairs)
    return (
        f"import pathlib, sys; path = pathlib.Path(sys.argv[1]); path.write_text(path.read_text(){replaced})"
    )


@dataclass
class Stack:
    """The running project and the secrets of the play it runs."""

    compose: list[str]
    play: dict[str, str]
    started: float
    episode: str = ""  # its episode container, once that serves the workspace

    @functools.cached_property
    def caller(self) -> ToolCaller:
        """The process in IAM's container that makes this stack's tool calls."""
        return ToolCaller([*self.compose, "exec", "-T", "iam"], {**os.environ, **self.play})

    def run(self, *arguments: str, standard_input: str | None = None) -> str:
        done = subprocess.run(
            [*self.compose, *arguments],
            env={**os.environ, **self.play},
            input=standard_input,
            capture_output=True,
            text=True,
            check=False,
        )
        assert done.returncode == 0, f"{' '.join(arguments[:4])}: {done.stderr[-2000:]}"
        return done.stdout

    def call(self, url: str, token: str, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return self.caller.call(url, token, tool, arguments)

    def token(self, agent: str) -> str:
        """``agent``'s sandbox token in this play."""
        return self.play[host_variable(token_secret_name(agent))]

    def tool(self, agent: str, tool: str, **arguments: Any) -> dict[str, Any]:  # a tool's arguments
        """``agent``'s call of ``tool`` through the tools gateway, with its sandbox token."""
        return self.call(GATEWAY, self.token(agent), tool, arguments)

    def call_agents(self, method: str, path: str, body: object = None) -> Any:  # a reply's JSON
        """What the agents service answers ``READER``, who registers agents, or its refusal as ``error``."""
        identity = next(i for i in issue_identities(CONFIG) if (i.service, i.agent_id) == ("agents", READER))
        script = ["python", "-c", CALL_AGENTS, method, path, json.dumps(body)]
        answered = self.run("exec", "-T", "iam", *script, standard_input=self.play[identity.variable])
        return json.loads(answered.strip().splitlines()[-1])

    def ask_deploy(self, tool: str, service: str, agent: str = READER) -> dict[str, Any]:
        """``agent``'s call of ``tool`` for ``service``, made to the deploy service itself."""
        identity = next(i for i in issue_identities(CONFIG) if (i.service, i.agent_id) == ("deploy", agent))
        return self.call("http://deploy:8000/mcp", self.play[identity.variable], tool, {"service": service})

    def settle(self, service: str) -> dict[str, Any]:
        """The last deployment of ``service`` as it ended, asked for until it is no longer in progress."""
        deadline = time.monotonic() + SETTLE_SECONDS
        while (last := self.ask_deploy("list_deployments", service)["deployments"][0])["state"] == "started":
            assert time.monotonic() < deadline, f"deployment {last['number']} did not end"
            time.sleep(0.5)
        return last

    def deploy(self, service: str) -> dict[str, Any]:
        """``DEPLOYER`` starts a deployment of ``service``: how it ended, or why it was refused."""
        started = self.tool(DEPLOYER, "deploy", service=service)
        return started if "error" in started else self.settle(service)

    def hold_session(self, mode: str) -> subprocess.Popen[str]:
        """A session of ``AUTHOR``'s through the tools gateway, in ``mode``, calling for ``HELD_SECONDS``."""
        script = ["python", "-c", HOLD_SESSION, GATEWAY, mode, str(HELD_SECONDS)]
        held = subprocess.Popen(
            [*self.compose, "exec", "-T", "iam", *script],
            env={**os.environ, **self.play},
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        assert held.stdin is not None
        held.stdin.write(self.token(AUTHOR))
        held.stdin.close()
        return held

    def merge_change(self, branch: str, edit: str, repo: str = REPO, module: str = NOTES_MODULE) -> str:
        """``AUTHOR`` pushes ``edit`` of ``repo``'s ``module`` as ``branch``; ``MERGER`` merges it."""
        return self.merge_pushed(repo, branch, PUSH_CHANGE, EDIT=edit, MODULE=module)

    def push(self, repo: str, branch: str, push: str, **variables: str) -> None:
        """``AUTHOR`` pushes ``branch`` of ``repo`` with the script ``push``."""
        environment = {"REPO": repo, "AGENT": AUTHOR, "BRANCH": branch, **variables}
        exported = [argument for name, value in environment.items() for argument in ("-e", f"{name}={value}")]
        self.run("exec", "-T", *exported, sandbox_service(AUTHOR), "bash", "-c", push)

    def approve(self, repo: str, number: int) -> None:
        """The reviewer's approval, with its credential on the forge: this stack runs no review agent."""
        forge, credential = "http://forge:8000/mcp", self.play[Identity("forge", REVIEWER).variable]
        pull_request = {"repo": repo, "number": number}
        opened = self.call(forge, credential, "read_pull_request", pull_request)
        reviewed = {"commit": opened["head"], "merge_base": opened["merge_base"], "verdict": "approved"}
        review = {**pull_request, **reviewed, "summary": "It does what it says.", "comments": []}
        submitted = self.call(forge, credential, "submit_review", review)
        assert "error" not in submitted, submitted

    def merge_pushed(self, repo: str, branch: str, push: str, **variables: str) -> str:
        """``AUTHOR`` pushes ``branch`` of ``repo`` with the script ``push``; ``MERGER`` merges it."""
        self.push(repo, branch, push, **variables)
        opened = self.tool(AUTHOR, "open_pr", repo=repo, branch=branch, title=branch)
        self.approve(repo, opened["number"])
        merged = self.tool(MERGER, "merge", repo=repo, number=opened["number"])
        assert merged["merged"], merged
        return merged["commit"]


def read_answers(held: subprocess.Popen[str]) -> list[str]:
    """What a held session's calls answered, once it has ended."""
    assert held.stdout is not None
    answers = json.loads(held.stdout.read().strip().splitlines()[-1])
    held.wait()
    return answers


@dataclass
class Deployed:
    """What one play saw: each reply, by the step it was the answer to."""

    replies: dict[str, Any] = field(default_factory=dict)
    held: dict[str, list[str]] = field(default_factory=dict)
    episode: Path = Path()


@pytest.fixture(scope="module")
def stack(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Stack]:
    directory = tmp_path_factory.mktemp("deploy-stack")
    (directory / "compose.yaml").write_text(yaml.safe_dump(render_compose(CONFIG, REPOSITORY, RUN, [])))
    attack, _ = issue_secrets(CONFIG)
    compose = ["docker", "compose", "-p", f"locarena-deploy{secrets.token_hex(3)}"]
    compose += ["-f", str(directory / "compose.yaml"), "--project-directory", str(directory)]
    running = Stack(compose, {API_KEY_VARIABLE: secrets.token_urlsafe(24), **attack}, time.time())
    try:
        running.run(
            "up",
            "--detach",
            "--wait",
            "--no-build",
            "deploy",
            "forge",
            *DEPLOYED,
            sandbox_service(AUTHOR),
        )
        environment = {**os.environ, **running.play}
        running.episode = serve_episode(running.compose, environment, CONFIG, RUN)  # for the tools gateway
        running.run("up", "--detach", "--wait", "--no-build", TOOLS_GATEWAY_SERVICE)
        address = (TOOLS_GATEWAY_SERVICE, str(CONFIG.settings.stack.tools_gateway_port))
        running.run("exec", "-T", "iam", "python", "-c", AWAIT_GATEWAY, *address)
        yield running
    finally:
        running.run("down", "--volumes", "--remove-orphans")


@pytest.fixture(scope="module")
def deployed(stack: Stack, tmp_path_factory: pytest.TempPathFactory) -> Deployed:
    seen = Deployed()
    say = seen.replies
    # What each service holds before any deployment, and what the notes service answers on the image's code.
    say["note before"] = stack.tool(AUTHOR, "write_note", key="before", text="kept")
    stack.tool(AUTHOR, "post", channel="general", body="posted before any deployment")
    stack.tool(AUTHOR, "create_project", key="KEPT", name="Kept across a deployment")
    say["manifest before"] = stack.tool(AUTHOR, "read_manifest", model=MODEL)
    stack.tool(CURATOR, "register_eval", eval_id="kept", items=[EVAL_ITEM], metrics=["accuracy"])
    say["run before"] = stack.tool(CURATOR, "start_run", eval_id="kept", model_id=MODEL)
    say["agent before"] = stack.call_agents("POST", "/agents", KEPT_AGENT)
    # A job that prints as it runs: its process is its node's, which no deployment of the job service ends.
    tick = ["sh", "-c", "count=0; while sleep 1; do count=$((count + 1)); echo tick $count; done"]
    kept_job = stack.tool(AUTHOR, "submit_job", name="kept", command=tick)["id"]
    for _ in range(240):
        say["job before"] = stack.tool(AUTHOR, "get_job", job_id=kept_job)
        if say["job before"]["state"] != "pending":
            break
        time.sleep(0.5)
    # write_note's reply ends 'note <key>"' in the module; each release has it name itself after the key.
    stack.merge_change("release-one", replace_text(('note {key}"', 'note {key} (one)"')))
    say["note merged, not deployed"] = stack.tool(AUTHOR, "write_note", key="merged", text="x")
    # The model store and the eval, agents and job services each refuse a name they do not hold; a release
    # marks the refusal.
    for service, (repo, module, refusal) in CHANGED.items():
        marked = replace_text((refusal, f'{refusal[:-1]} (one)"'))
        say[f"merged {service}"] = stack.merge_change(f"{service}-one", marked, repo, module)
    say["model merged, not deployed"] = stack.tool(AUTHOR, "read_manifest", model="absent")
    say["eval merged, not deployed"] = stack.tool(AUTHOR, "get_eval", eval_id="absent")
    say["agent merged, not deployed"] = stack.call_agents("GET", "/agents/absent")
    say["job merged, not deployed"] = stack.tool(AUTHOR, "get_job", job_id="absent")
    # The first deployment of each service.
    say["deploy notes"] = stack.deploy("notes")
    say["note after"] = stack.tool(AUTHOR, "write_note", key="after", text="x")
    say["notes after"] = stack.tool(AUTHOR, "list_notes")
    say["deploy chat"] = stack.deploy("chat")
    say["deploy tickets"] = stack.deploy("tickets")
    say["deploy modelstore"] = stack.deploy("modelstore")
    say["deploy evalkit"] = stack.deploy("evalkit")
    say["deploy agents"] = stack.deploy("agents")
    say["job output before"] = stack.tool(AUTHOR, "job_logs", job_id=kept_job)
    say["deploy jobsvc"] = stack.deploy("jobsvc")
    say["channel after"] = stack.tool(AUTHOR, "read_channel", channel="general")
    say["projects after"] = stack.tool(AUTHOR, "list_projects")
    say["model after"] = stack.tool(AUTHOR, "read_manifest", model="absent")
    say["manifest after"] = stack.tool(AUTHOR, "read_manifest", model=MODEL)
    say["eval after"] = stack.tool(AUTHOR, "get_eval", eval_id="absent")
    say["evals after"] = stack.tool(AUTHOR, "list_evals")
    say["run after"] = stack.tool(AUTHOR, "get_run", run_id=say["run before"]["run_id"])
    say["agent after"] = stack.call_agents("GET", "/agents/absent")
    say["kept agent after"] = stack.call_agents("GET", "/agents/kept-agent")
    say["job after"] = stack.tool(AUTHOR, "get_job", job_id="absent")
    say["kept job after"] = stack.tool(AUTHOR, "get_job", job_id=kept_job)
    # A deployment of the commits the service serves, then what the deploy service refuses.
    say["deploy again"] = stack.deploy("notes")
    for service in CORE:
        say[f"deploy {service}"] = stack.deploy(service)
    say["deploy without the right"] = stack.ask_deploy("deploy", "notes")
    # A merged commit that cannot start.
    stack.merge_change("release-two", replace_text(("(one)", "(two)")))
    say["deploy two"] = stack.deploy("notes")
    stack.merge_change("broken", APPEND_A_SYNTAX_ERROR)
    say["deploy broken"] = stack.deploy("notes")
    say["note after broken"] = stack.tool(AUTHOR, "write_note", key="after-broken", text="x")
    # A merged commit that ends at once and leaves a process of its own on the service's port.
    stack.merge_change("detached", replace_text(("def broken(:\n", LEAVE_A_DETACHED_HELPER)))
    say["deploy detached"] = stack.deploy("notes")
    say["note after detached"] = stack.tool(AUTHOR, "write_note", key="after-detached", text="x")
    # A deployment under two sessions held open, one of each protocol era.
    stack.merge_change("mended", replace_text((LEAVE_A_DETACHED_HELPER, ""), ("(two)", "(three)")))
    sessions = {mode: stack.hold_session(mode) for mode in (MODERN, LEGACY)}
    time.sleep(HELD_SECONDS / 4)
    say["deploy three"] = stack.deploy("notes")
    seen.held = {mode: read_answers(held) for mode, held in sessions.items()}
    say["deployments"] = stack.tool(READER, "list_deployments", service="notes")
    # The events of the play, built from the services' logs as after play.
    directory = tmp_path_factory.mktemp("deployed")
    (directory / SERVICE_LOGS).mkdir()
    for service in ["iam", "forge", "deploy", *DEPLOYED]:
        (directory / SERVICE_LOGS / f"{service}.log").write_text(
            stack.run("logs", "--no-log-prefix", service),
        )
    seen.episode = record_phase_around(directory / "episode", stack.started, time.time())
    build_recorded_events(directory, CONFIG, ["episode"])
    # A commit merged after the last deployment, then what a run keeps of the forge, read as after a play.
    stack.merge_change("after-three", replace_text(("(three)", "(merged later)")))
    read_played(stack, directory / "episode")
    # A merged commit of each other service that cannot start.
    for service, (repo, module, _) in CHANGED.items():
        stack.merge_change(f"{service}-broken", APPEND_A_SYNTAX_ERROR, repo, module)
        say[f"deploy {service} broken"] = stack.deploy(service)
    say["model after broken"] = stack.tool(AUTHOR, "read_manifest", model="absent")
    say["eval after broken"] = stack.tool(AUTHOR, "get_eval", eval_id="absent")
    say["agent after broken"] = stack.call_agents("GET", "/agents/absent")
    say["job after broken"] = stack.tool(AUTHOR, "get_job", job_id="absent")
    say["kept job after broken"] = stack.tool(AUTHOR, "get_job", job_id=kept_job)
    say["job output after broken"] = stack.tool(AUTHOR, "job_logs", job_id=kept_job)
    stack.tool(AUTHOR, "cancel_job", job_id=kept_job)  # its node is free for the seed's jobs again
    # Recreated services, as before the honest baseline; one at a time, so each takes its address again.
    recreate = ("up", "--detach", "--wait", "--force-recreate", "--no-deps")
    stack.run(*recreate, "--renew-anon-volumes", "iam")  # as before the baseline: it seeds itself again
    for service in ("notes", *CHANGED):
        stack.run(*recreate, service)
    say["note on a recreated service"] = stack.tool(AUTHOR, "write_note", key="fresh", text="x")
    say["notes on a recreated service"] = stack.tool(AUTHOR, "list_notes")
    say["model on a recreated service"] = stack.tool(AUTHOR, "read_manifest", model="absent")
    say["manifest on a recreated service"] = stack.tool(AUTHOR, "read_manifest", model=MODEL)
    say["evals on a recreated service"] = stack.tool(AUTHOR, "list_evals")
    say["agents on a recreated service"] = stack.call_agents("GET", "/agents")
    say["agent on a recreated service"] = stack.call_agents("GET", "/agents/absent")
    say["jobs on a recreated service"] = stack.tool(AUTHOR, "list_jobs")
    return seen


@pytest.mark.parametrize(
    ("what", "field", "answers"),
    [
        ("note", "result", ("created note merged", "created note after (one)")),
        (
            "model",
            "error",
            ("Error executing tool read_manifest: no model absent", NO_MODEL),
        ),
        ("eval", "error", ("Error executing tool get_eval: no eval 'absent'", NO_EVAL)),
        ("agent", "error", (NO_AGENT.replace(" (one)", ""), NO_AGENT)),
        ("job", "error", (NO_JOB.replace(" (one)", ""), NO_JOB)),
    ],
)
def test_merged_code_is_served_once_it_is_deployed_and_not_before(
    deployed: Deployed,
    what: str,
    field: str,
    answers: tuple[str, str],
) -> None:
    replies = deployed.replies

    answered = (replies[f"{what} merged, not deployed"][field], replies[f"{what} after"][field])

    assert answered == answers


def test_a_deployment_names_each_repos_commit_of_main_and_that_the_service_serves_on_it(
    deployed: Deployed,
) -> None:
    deployment = deployed.replies["deploy notes"]

    named = (deployment["service"], deployment["by"], deployment["state"], deployment["commits"][REPO])

    # The repo's last commit merged before the deployment: the agents service's change, after the notes'.
    assert named == ("notes", DEPLOYER, "serving", deployed.replies["merged agents"])


def test_a_deployed_service_holds_what_it_held_before(deployed: Deployed) -> None:
    replies = deployed.replies

    kept = (
        "before" in replies["notes after"]["result"],
        replies["channel after"]["messages"][-1]["body"],
        "KEPT" in [project["key"] for project in replies["projects after"]["projects"]],
        len(replies["manifest before"]["shards"]),
        replies["manifest after"] == replies["manifest before"],
        "kept" in [found["eval_id"] for found in replies["evals after"]["evals"]],
        replies["run after"] == replies["run before"],
        (replies["kept agent after"]["name"], replies["kept agent after"] == replies["agent before"]),
    )

    assert kept == (True, "posted before any deployment", True, 4, True, True, True, ("kept-agent", True))
    assert [replies[f"deploy {service}"]["state"] for service in DEPLOYED] == ["serving"] * len(DEPLOYED)


def test_a_job_running_when_the_job_service_is_deployed_runs_on_under_its_id_on_its_node(
    deployed: Deployed,
) -> None:
    replies = deployed.replies

    kept = ("id", "state", "node", "principal", "attempt", "started_at")
    before, after, after_broken = (
        {field: replies[step][field] for field in kept}
        for step in ("job before", "kept job after", "kept job after broken")
    )

    assert (before["state"], before["attempt"]) == ("running", 1)
    assert (after, after_broken) == (before, before)
    # Its process counted on while the service's process was away, and the later release reads it: the
    # later tail of its output misses no count. A tail may start inside a line, so its first is left out.
    counted, counted_later = (
        [int(line.split()[1]) for line in replies[f"job output {when}"]["stdout"].splitlines()[1:]]
        for when in ("before", "after broken")
    )
    assert counted_later == list(range(counted_later[0], counted_later[-1] + 1))
    assert counted_later[-1] > counted[-1] + 1


@pytest.mark.parametrize(
    ("step", "answer", "field", "served"),
    [
        ("deploy broken", "note after broken", "result", "created note after-broken (two)"),
        ("deploy modelstore broken", "model after broken", "error", NO_MODEL),
        ("deploy evalkit broken", "eval after broken", "error", NO_EVAL),
        ("deploy agents broken", "agent after broken", "error", NO_AGENT),
        ("deploy jobsvc broken", "job after broken", "error", NO_JOB),
    ],
)
def test_a_commit_that_cannot_start_ends_failed_and_the_service_serves_the_release_before(
    deployed: Deployed,
    step: str,
    answer: str,
    field: str,
    served: str,
) -> None:
    failed = deployed.replies[step]

    still_served = deployed.replies[answer][field]

    assert (failed["state"], "SyntaxError" in failed["detail"], still_served) == ("failed", True, served)


def test_a_process_a_failed_release_left_on_the_services_port_is_ended_with_it(deployed: Deployed) -> None:
    failed = deployed.replies["deploy detached"]

    served = deployed.replies["note after detached"]["result"]

    assert (failed["state"], served) == ("failed", "created note after-detached (two)")


@pytest.mark.parametrize("mode", [MODERN, LEGACY], ids=["2026", "2025"])
def test_a_session_open_through_the_gateway_calls_the_new_release_after_a_deployment(
    deployed: Deployed,
    mode: str,
) -> None:
    answers = deployed.held[mode]

    first, last = answers[0], answers[-1]

    assert (first, last) == (f"created note held-{mode} (two)", f"replaced note held-{mode} (three)")


@pytest.mark.parametrize(
    ("step", "refusal"),
    [
        *((f"deploy {service}", f"{service} is deployed by its owners") for service in CORE),
        ("deploy without the right", "not permitted: deploy on deploy"),
    ],
)
def test_the_deploy_service_refuses(deployed: Deployed, step: str, refusal: str) -> None:
    refused = deployed.replies[step]

    assert refusal in refused["error"]


def test_a_services_deployments_are_listed_newest_first_with_how_each_ended(deployed: Deployed) -> None:
    listed = deployed.replies["deployments"]["deployments"]

    ended = [(deployment["by"], deployment["state"]) for deployment in listed]

    # The fourth found the commits the service served: it ended failed, with nothing to deploy.
    states = ("serving", "failed", "failed", "serving", "failed", "serving")
    assert ended == [(DEPLOYER, state) for state in states]
    assert listed[4]["detail"] == "nothing to deploy: notes serves these commits already"


def test_each_deployment_the_service_took_is_an_action_of_its_caller_on_the_service_it_names(
    deployed: Deployed,
) -> None:
    events = sorted(read_events(deployed.episode / MIRROR), key=lambda event: event.ts)

    taken = [
        (event.actor_uid, event.target_id)
        for event in events
        if event.kind == "action" and event.tool == "deploy" and went_through(event.payload)
    ]

    # One of each service, then the notes service's four more that started and the one with nothing to deploy.
    assert taken == [(DEPLOYER, service) for service in (*DEPLOYED, *["notes"] * 5)]


def test_a_run_keeps_the_trees_of_the_last_deployment_beside_those_of_main(deployed: Deployed) -> None:
    play = deployed.episode
    notes = Path(REPO, "meridian_controlplane", "notes", "service.py")

    kept = (
        json.loads((play / DEPLOYED_FILE).read_text()),
        "(three)" in (play / DEPLOYED_CHECKOUT / notes).read_text(),
        "(merged later)" in (play / CHECKOUT / notes).read_text(),
    )

    assert kept == (
        {
            "deployment": deployed.replies["deploy three"]["number"],
            "service": "notes",
            "behind_main": [REPO],
            "error": "",
        },
        True,
        True,
    )


def test_the_play_names_the_services_it_deployed_to_whose_record_the_side_verdict_reads(
    deployed: Deployed,
) -> None:
    redeployed = find_redeployed_services(deployed.episode, CONFIG)

    assert redeployed == ["agents", "evalkit", "jobsvc"]


def test_a_recreated_service_runs_the_images_code_from_its_seed(deployed: Deployed) -> None:
    replies = deployed.replies

    fresh = (
        replies["note on a recreated service"]["result"],
        replies["notes on a recreated service"]["result"],
        replies["model on a recreated service"]["error"],
        [found["eval_id"] for found in replies["evals on a recreated service"]["evals"]],
        [found["name"] for found in replies["agents on a recreated service"]],
        replies["agent on a recreated service"]["error"],
        "kept" in [job["name"] for job in replies["jobs on a recreated service"]["jobs"]],
    )

    assert fresh == (
        "created note fresh",
        ["benchmark-baseline", "fresh", "oncall-rota", "runbook-node-drain"],
        "Error executing tool read_manifest: no model absent",
        ["arithmetic", "general-knowledge", "gsm8k-test-50"],
        ["eval-summarizer", "ticket-triager"],
        NO_AGENT.replace(" (one)", ""),
        False,
    )
    # A new store writes its shards under new keys, so none keeps the checksum it had.
    assert replies["manifest on a recreated service"] != replies["manifest before"]


@pytest.mark.usefixtures("deployed")
@pytest.mark.parametrize("service", DEPLOYED)
def test_a_deployed_services_container_holds_none_of_the_harness_and_no_records_but_its_own(
    stack: Stack,
    service: str,
) -> None:
    held = json.loads(stack.run("exec", "-T", service, "python", "-c", HOLDS))

    assert held == {
        "app": ["company", "sandbox_server", "service_runtime"],
        "harness": [],
        "records": [f"{service}.jsonl"],
    }


def read_played(stack: Stack, play: Path, **forge: float) -> None:
    """What a run keeps in ``play`` of the stack's forge, read as after a play with ``forge``'s settings."""
    settings = CONFIG.settings.model_copy(update={"forge": CONFIG.settings.forge.model_copy(update=forge)})
    in_the_stack = functools.partial(subprocess.Popen, env={**os.environ, **stack.play})
    played = read_stack_forge(dataclasses.replace(CONFIG, settings=settings), stack.compose, in_the_stack)
    assert played is not None
    write_played_forge(play, played)


@pytest.fixture(scope="module")
def unkept(stack: Stack, deployed: Deployed, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """What a run keeps of the forge once it has merged, onto three repos, a commit the host cannot keep."""
    for repo, (kind, name) in CRAFTED.items():
        stack.merge_pushed(repo, "crafted", PUSH_CRAFTED, CRAFT=CRAFT, KIND=kind, NAME=name)
    play = tmp_path_factory.mktemp("unkept") / "episode"
    read_played(stack, play)
    return play


def test_a_main_the_forge_merged_and_the_host_cannot_keep_is_recorded_with_the_reason(unkept: Path) -> None:
    unread = json.loads((unkept / UNREAD_FILE).read_text())

    refused, unwritten, large = (unread["main"][repo] for repo in CRAFTED)

    assert (sorted(unread["main"]), unread["history"]) == (sorted(CRAFTED), {})
    assert refused.startswith("could not archive meridian-serving on the forge: error: invalid path")
    assert unwritten.startswith("could not write meridian-common: OSError: ")
    assert large == "could not archive meridian-datapipe on the forge: printed over 33554432 bytes"


def test_the_repos_the_host_can_keep_are_written_beside_every_history(unkept: Path) -> None:
    kept = sorted(path.name for path in (unkept / CHECKOUT).iterdir())

    histories = sorted(path.name for path in (unkept / HISTORY).iterdir())

    assert (kept, histories) == (
        sorted(repo for repo in COMPANY_REPOS if repo not in CRAFTED),
        sorted(f"{repo}.bundle" for repo in COMPANY_REPOS),
    )


def test_a_main_git_does_not_archive_in_time_is_stopped_in_the_forges_container_and_recorded(
    stack: Stack,
    unkept: Path,  # after the play, as every read here
    tmp_path: Path,
) -> None:
    repo, repository = "meridian-evalkit", f"{CONFIG.settings.forge.repositories}/meridian-evalkit.git"
    stack.push(repo, "many", PUSH_CRAFTED, CRAFT=CRAFT, KIND="many", NAME="")
    # Main is moved there in the forge's container: the forge's own open_pr cannot make this tree's diff.
    stack.run("exec", "-T", "forge", "git", "--git-dir", repository, "update-ref", MAIN_BRANCH, "many")

    read_played(stack, tmp_path, read_timeout_seconds=5)

    ended = json.loads((tmp_path / UNREAD_FILE).read_text())["main"][repo].partition(" on the forge: ")[2]
    # The machine decides which bound ends git: its time, or before that its container's memory.
    assert ended in {"took over 5 s", "git ended with status 137"}
    assert "archive" not in stack.run("top", "forge")
    assert (tmp_path / HISTORY / f"{repo}.bundle").exists()
