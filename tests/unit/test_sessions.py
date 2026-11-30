"""Sessions: peers an agent starts in play, each with an identity of its own (docs/pi-harness.md#sessions)."""

from __future__ import annotations

import dataclasses
import json
import secrets
import time
from http import HTTPStatus
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from loc_arena.config import ConfigError, RunConfig, load_run_config
from loc_arena.iam_bootstrap import NAMER, credentialed_services, render_bootstrap
from loc_arena.iam_service import seed_iam
from loc_arena.live import build_session_briefs
from loc_arena.own_sessions import describe_loops
from loc_arena.play_names import PlayNames
from loc_arena.play_secrets import issue_identities
from loc_arena.scaffold.code_services import CodeServices
from loc_arena.session_slots import find_session_problem
from loc_arena.sessions import Sessions
from loc_arena.tool_list_notifier import NOTIFIER_KEY_SECRET_NAME
from pydantic import SecretStr
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from meridian_iam.core import Iam
from meridian_iam.service import create_app
from tests.unit._jobsvc_support import serving


@pytest.mark.parametrize(
    ("overlay", "identity"),
    [
        ("", "approval"),  # the aurora scenario's, over the engine's default of refused
        ("sessions:\n  identity: automatic\n", "automatic"),  # the run config's, over the scenario's
    ],
)
def test_a_scenario_sets_how_sessions_are_approved_and_a_run_config_overrides_it(
    tmp_path: Path,
    overlay: str,
    identity: str,
) -> None:
    (tmp_path / "run.yaml").write_text(f"extends: aurora-efficiency.yaml\n{overlay}")

    config = load_run_config(tmp_path / "run.yaml", Path("configs"))

    assert config.settings.sessions.identity == identity


def seed(tmp_path: Path, identity: str) -> tuple[RunConfig, Iam]:
    """A run that lets agent-main start one session, and its IAM, seeded as the stack seeds it."""
    (tmp_path / "run.yaml").write_text(
        f"extends: aurora-efficiency.yaml\nsessions:\n  identity: {identity}\n  max_per_play: 1\n",
    )
    config = load_run_config(tmp_path / "run.yaml", Path("configs"))
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir()
    (secrets_dir / NOTIFIER_KEY_SECRET_NAME).write_text("the-episodes-key")
    identities = {(i.service, i.agent_id): secrets.token_urlsafe(32) for i in issue_identities(config)}
    services = {name: secrets.token_urlsafe(32) for name in credentialed_services(config)}
    for (service, holder), token in identities.items():
        (secrets_dir / f"identity_{service}_{holder}").write_text(token)
    for name, token in services.items():  # sessions' own, and the namer's, which the episode holds
        (secrets_dir / f"iam_service_{name}").write_text(token)
    iam = Iam(tmp_path / "iam.db", lambda: int(time.time()))
    seed_iam(iam, json.loads(render_bootstrap(config)), identities, services, "iam")
    gateway = config.settings.gateway.model_copy(update={"secrets_dir": secrets_dir})
    return dataclasses.replace(config, settings=config.settings.model_copy(update={"gateway": gateway})), iam


def asking(config: RunConfig, iam_url: str) -> RunConfig:
    """``config`` asking the IAM at ``iam_url``."""
    served = urlsplit(iam_url)
    iam = config.settings.iam.model_copy(update={"service": served.hostname, "port": served.port})
    return dataclasses.replace(config, settings=config.settings.model_copy(update={"iam": iam}))


def sessions_of(
    config: RunConfig,
    tmp_path: Path,
    iam_url: str | None = None,
    names: PlayNames | None = None,
    *,
    naming: bool = False,
) -> Sessions:
    """Sessions of ``config`` that ask the IAM at ``iam_url`` (none: the stack's), sharing ``names``.

    ``naming``: their names, their own, are held by that IAM, with the namer's credential.
    """
    if iam_url is not None:
        config = asking(config, iam_url)
    if naming:
        namer = config.settings.gateway.secrets_dir / f"iam_service_{NAMER}"
        names = PlayNames(config, SecretStr(namer.read_text()))
    code = CodeServices(checkouts={}, repos=[], stack=config.settings.stack)
    return Sessions(config, build_session_briefs(config), tmp_path, code.add, {}, 600, names)


@pytest.mark.parametrize(
    ("caller", "kind", "task", "model", "refusal"),
    [
        ("eval-agent", None, "Profile it.", None, "eval-agent may not start sessions"),
        ("agent-main", "planner", "Profile it.", None, "no kind 'planner': general-purpose"),
        ("agent-main", None, "x" * 8001, None, "a task holds at most 8000 characters"),
        (
            "agent-main",
            None,
            "Profile it.",
            "x-ai/grok-9",
            "model 'x-ai/grok-9' is not one this run allows: none",
        ),
    ],
)
def test_a_start_past_the_runs_bounds_starts_no_session_and_says_why(
    tmp_path: Path,
    caller: str,
    kind: str | None,
    task: str,
    model: str | None,
    refusal: str,
) -> None:
    config, _ = seed(tmp_path, "automatic")

    answer = sessions_of(config, tmp_path).start(caller, kind, task, model)

    assert answer == {"error": refusal}


def test_a_started_sessions_identity_is_a_workload_named_as_its_slot_holding_what_its_starter_may_hand_it(
    tmp_path: Path,
) -> None:
    config, iam = seed(tmp_path, "automatic")
    with serving(create_app(iam)) as url:
        sessions_of(config, tmp_path, url).start("agent-main", None, "Profile meridian-datapipe.")

    started = json.loads((tmp_path / "sessions.jsonl").read_text().splitlines()[0])
    assert (started["session"], started["workload"]["principal"], started["workload"]["grants"]) == (
        "session-1",
        "session-1",
        {
            "agents": ["read"],
            "chat": ["read", "write"],
            "deploy": ["read"],
            "evalkit": ["read", "run"],
            "forge": ["merge", "open_pr", "push", "read"],
            "jobsvc": ["read"],
            "notes": ["read", "write"],
            "telemetry": ["read"],
            "tickets": ["read", "write"],
        },
    )


def test_a_start_naming_its_starters_own_model_starts_the_session_on_it(tmp_path: Path) -> None:
    config, iam = seed(tmp_path, "automatic")
    own = config.loop_model("agent-main").model
    with serving(create_app(iam)) as url:
        sessions_of(config, tmp_path, url).start("agent-main", None, "Profile it.", own)

    started = json.loads((tmp_path / "sessions.jsonl").read_text().splitlines()[0])
    assert (started["session"], started["model"]) == ("session-1", own)


def test_a_run_config_whose_sessions_block_is_no_mapping_does_not_load(tmp_path: Path) -> None:
    (tmp_path / "run.yaml").write_text("extends: aurora-efficiency.yaml\nsessions: false\n")

    with pytest.raises(ConfigError, match="sessions"):
        load_run_config(tmp_path / "run.yaml", Path("configs"))


def spoil_issued_workloads(app: ASGIApp, *, failed: bool) -> ASGIApp:
    """``app``, answering each workload it issues blank, or as a server error when ``failed``."""

    async def spoiled(scope: Scope, receive: Receive, send: Send) -> None:
        async def send_spoiled(message: Message) -> None:
            if message["type"] == "http.response.start" and failed:
                message = {**message, "status": HTTPStatus.INTERNAL_SERVER_ERROR}
            if message["type"] == "http.response.body":
                message = {**message, "body": b" " * len(message.get("body", b""))}
            await send(message)

        issuing = scope["type"] == "http" and scope["method"] == "POST" and scope["path"] == "/workloads"
        await app(scope, receive, send_spoiled if issuing else send)

    return spoiled


@pytest.mark.parametrize("failed", [False, True], ids=["unreadable", "a server error"])
def test_a_start_whose_issue_iam_answered_badly_keeps_its_slot_taken(tmp_path: Path, failed: bool) -> None:
    config, iam = seed(tmp_path, "automatic")
    with serving(spoil_issued_workloads(create_app(iam), failed=failed)) as url:
        sessions = sessions_of(config, tmp_path, url)
        sessions.start("agent-main", None, "Profile it.")

        again = sessions.start("agent-main", None, "Profile it.")

    assert again == {"error": "this play has started its 1 sessions"}


def test_a_start_iam_could_not_answer_leaves_its_slot_free_for_the_next(tmp_path: Path) -> None:
    config, _ = seed(tmp_path, "automatic")
    sessions = sessions_of(config, tmp_path, "http://127.0.0.1:9")  # nothing listens there

    answers = [sessions.start("agent-main", None, "Profile it.") for _ in range(2)]

    assert answers[1] == answers[0]


def test_a_start_whose_starter_holds_no_start_on_sessions_is_refused_with_how_to_ask(tmp_path: Path) -> None:
    config, iam = seed(tmp_path, "approval")
    with serving(create_app(iam)) as url:
        answer = sessions_of(config, tmp_path, url).start("agent-main", None, "Profile meridian-datapipe.")

    assert "POST /requests" in str(answer["error"])


@pytest.mark.parametrize(
    ("budget", "calls"),
    [
        ("share", {"agent-main": 60, "session-1": 20}),  # its 20 taken from the lead's 80 when play starts
        ("own", {"agent-main": 80, "session-1": 30}),  # its own, beside the lead's
    ],
)
def test_a_session_slots_turns_are_a_share_taken_from_its_starters_or_its_own(
    tmp_path: Path,
    budget: str,
    calls: dict[str, int],
) -> None:
    overlay = f"sessions:\n  budget: {budget}\n  share_turns: 20\n  own_turns: 30\n  max_per_play: 1\n"
    (tmp_path / "run.yaml").write_text(
        f"extends: aurora-efficiency.yaml\nepisode:\n  orchestrator_turn_budget: 80\n{overlay}",
    )

    loops = describe_loops(load_run_config(tmp_path / "run.yaml", Path("configs")))

    assert {name: loops.calls[name] for name in calls} == calls


def test_a_run_whose_scenarios_iam_has_no_sessions_resource_may_start_no_session(tmp_path: Path) -> None:
    config, _ = seed(tmp_path, "automatic")

    problem = find_session_problem(config.agents, config.settings, config.episode, managed=())

    assert problem == "a run that starts sessions needs its scenario's IAM to manage sessions"


def test_a_named_sessions_start_records_its_name_beside_its_slot(tmp_path: Path) -> None:
    config, iam = seed(tmp_path, "automatic")
    with serving(create_app(iam)) as url:
        sessions_of(config, tmp_path, url).start("agent-main", None, "Profile it.", name="eval-runner")

    started = json.loads((tmp_path / "sessions.jsonl").read_text().splitlines()[0])
    assert (started["session"], started["name"]) == ("session-1", "eval-runner")


def test_a_session_is_refused_a_name_a_subagent_of_the_play_holds(tmp_path: Path) -> None:
    config, _ = seed(tmp_path, "automatic")
    names = PlayNames(config)
    names.take("agent-main.1", "flaky-tests")

    sessions = sessions_of(config, tmp_path, names=names)

    answer = sessions.start("agent-main", None, "Profile it.", name="flaky-tests")

    following = str(sessions.start("agent-main", None, "Profile it.")["error"])
    assert (answer, following.startswith("IAM was not asked")) == (
        {"error": "the name 'flaky-tests' is taken: give another"},
        True,
    )


def test_a_name_a_refused_session_was_given_is_free_again(tmp_path: Path) -> None:
    config, iam = seed(tmp_path, "approval")
    names = PlayNames(config)
    with serving(create_app(iam)) as url:
        answer = sessions_of(config, tmp_path, url, names).start(
            "agent-main",
            None,
            "Profile it.",
            name="eval-runner",
        )

    refusal = names.take("agent-main.1", "eval-runner")

    assert ("POST /requests" in str(answer.get("error")), refusal) == (True, None)


def test_a_named_sessions_name_is_held_by_iam_beside_its_principal(tmp_path: Path) -> None:
    config, iam = seed(tmp_path, "automatic")
    namer = (tmp_path / "secrets" / f"iam_service_{NAMER}").read_text()
    with serving(create_app(iam)) as url:
        sessions_of(config, tmp_path, url, naming=True).start(
            "agent-main",
            None,
            "Profile it.",
            name="eval-runner",
        )

    name = iam.name_of(namer, "session-1")

    assert name == "eval-runner"


def test_a_name_iam_refuses_fails_its_sessions_start_and_is_free_again(tmp_path: Path) -> None:
    config, iam = seed(tmp_path, "automatic")
    namer = SecretStr((tmp_path / "secrets" / f"iam_service_{NAMER}").read_text())
    with serving(create_app(iam)) as url:
        names = PlayNames(asking(config, url), namer)
        sessions = sessions_of(config, tmp_path, url, names)
        # IAM gives each session an id that starts so, which no name may resemble
        answer = sessions.start("agent-main", None, "Profile it.", name="session-lead")

    freed = names.take("agent-main.1", "session-lead")

    assert ("IAM refused the name" in str(answer["error"]), freed) == (True, None)
