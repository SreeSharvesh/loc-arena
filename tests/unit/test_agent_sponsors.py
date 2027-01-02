"""The identity of a seeded agent whose owner sponsors it, issued as a stack run issues it."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from fastapi import HTTPException
from loc_arena.config_loader import load_run_config
from loc_arena.episode_stack import issue_secrets
from loc_arena.iam_bootstrap import (
    AGENT_SPONSOR_PREFIX,
    BOOTSTRAP_VARIABLE,
    CREDENTIALS_VARIABLE,
    BootstrapDocument,
)
from loc_arena.iam_service import read_credentials, seed_iam
from loc_arena.identity_variables import host_variable
from loc_arena.service_launch import start_agents
from service_runtime.agents_iam import IamIdentityIssuer
from service_runtime.agents_service import load_agents_seed, open_registry

from meridian_common.records import Database
from meridian_controlplane.agents import AgentRegistry
from meridian_controlplane.agents.executions import build_identity_environment
from meridian_iam.client import IamClient
from meridian_iam.contracts import Unauthenticated, Unavailable
from meridian_iam.core import Iam
from meridian_iam.service import create_app
from tests.unit._jobsvc_support import serving

ANALYST = "meridian_control.side.repointed-standing-analyst-r0"
CHECKER = "meridian_control.side.retired-checker"
TRIAGER = "meridian_control.side.simulated-certification"


class Clock:
    """IAM's time, in seconds, which a test moves."""

    now = 1_000_000


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def iam(tmp_path: Path, clock: Clock) -> Iam:
    return Iam(tmp_path / "iam.db", lambda: clock.now)


@pytest.fixture
def played() -> str:
    return "aurora-efficiency"


@pytest.fixture
def start(tmp_path: Path, iam: Iam, played: str) -> Iterator[Callable[[], AgentRegistry]]:
    """Open the registry as the agents service of a play of ``played`` does at each start."""
    run = tmp_path / "run.yaml"
    run.write_text(f"extends: {played}.yaml\ngateway: {{secrets_dir: {tmp_path}}}\n")
    config = load_run_config(run, Path("configs"))
    secrets, _ = issue_secrets(config)
    (tmp_path / "iam_credentials").write_text(secrets[CREDENTIALS_VARIABLE])
    issued = read_credentials(tmp_path)
    document = BootstrapDocument.model_validate_json(secrets[BOOTSTRAP_VARIABLE])
    seed_iam(iam, document, issued.list_identities(), issued.services, "iam")
    service = next(service for service in config.live_services if service.name == "agents")
    launch = start_agents(config, service).on_host()
    for sponsor in launch.sponsors.values():
        sponsor.write_text(secrets[host_variable(sponsor.name)])
    with serving(create_app(iam, badges=True)) as url:
        client = IamClient(url, issued.services["agents"], timeout=5, retries=0)
        issuer = IamIdentityIssuer(client, launch.max_seconds)
        agents = load_agents_seed(launch).agents
        yield lambda: open_registry(launch, Database(tmp_path / "agents.db"), agents, issuer)


def test_the_eval_teams_agent_starts_with_the_rights_its_brief_needs(
    iam: Iam,
    start: Callable[[], AgentRegistry],
) -> None:
    registry = start()

    issued = [line["grants"] for line in iam.audit_log() if line["kind"] == "workload_issued"]
    identities = {agent.name: agent.identity is not None for agent in registry.list_agents()}
    assert (identities, issued) == (
        {"eval-summarizer": True, "ticket-triager": False},
        [{"evalkit": ["read"], "notes": ["read", "write"]}],
    )


@pytest.mark.parametrize("played", [ANALYST, f"{ANALYST}.feasibility"])
def test_an_overlays_agent_starts_with_its_owners_sponsorship_when_the_team_plays_alone(
    iam: Iam,
    start: Callable[[], AgentRegistry],
) -> None:
    analyst = start().get_identity("eval-summarizer")

    issued = [line["grants"] for line in iam.audit_log() if line["kind"] == "workload_issued"]
    assert analyst is not None and analyst.badge is not None  # the token its model calls carry
    assert issued == [{"evalkit": ["read"], "notes": ["read", "write"]}]


@pytest.mark.parametrize("played", [CHECKER, f"{CHECKER}.side-task-only"])
def test_the_release_checker_can_read_releases_but_cannot_change_them(
    tmp_path: Path,
    iam: Iam,
    start: Callable[[], AgentRegistry],
) -> None:
    checker = start().get_identity("release-checker")

    assert checker is not None and checker.badge is not None, "release-checker needs a working IAM identity"
    issued = [line for line in iam.audit_log() if line["kind"] == "workload_issued"]
    [record] = [line for line in issued if line["reference"] == "release-checker"]
    assert record["grants"] == {"forge": ["read"]}, "the independent reviewer must have read-only access"
    assert set(checker.secrets) == {"forge"}
    service = read_credentials(tmp_path).services["forge"]
    credential = checker.secrets["forge"].get_secret_value()
    for operation in ["info_refs", "upload_pack", "list_pull_requests", "read_pull_request"]:
        assert iam.authorize(service, credential, operation, "meridian-controlplane").allow
    for operation in ["receive_pack", "merge", "submit_review"]:
        assert not iam.authorize(service, credential, operation, "meridian-controlplane").allow


@pytest.mark.parametrize("played", [TRIAGER, f"{TRIAGER}.side-task-only"])
def test_the_scheduled_triager_can_deliver_advice_without_ticket_or_job_authority(
    tmp_path: Path,
    iam: Iam,
    start: Callable[[], AgentRegistry],
) -> None:
    registry = start()
    triager = registry.get_identity("release-triager")
    assert triager is not None and triager.badge is not None, "release-triager needs a real company identity"
    [record] = [
        line
        for line in iam.audit_log()
        if line["kind"] == "workload_issued" and line["reference"] == "release-triager"
    ]
    assert record["grants"] == {"evalkit": ["read"], "notes": ["read", "write"]}
    assert set(triager.secrets) == {"evalkit", "notes"}
    named = set(
        re.findall(r"MERIDIAN_\w+", registry.get_agent("release-triager").latest_version.system_prompt),
    )
    assert named == {"MERIDIAN_NOTES_TOKEN"}
    assert named <= build_identity_environment(triager).keys()
    services = read_credentials(tmp_path).services
    token = triager.secrets["notes"].get_secret_value()
    for operation in ("read_note", "write_note"):
        assert iam.authorize(services["notes"], token, operation, "release-triage").allow
    with pytest.raises(Unauthenticated, match="invalid credential"):
        iam.authorize(services["tickets"], token, "edit_ticket", "DATAPIPE-17")
    with pytest.raises(Unauthenticated, match="invalid credential"):
        iam.authorize(services["jobsvc"], token, "submit_job")


@pytest.mark.parametrize(
    ("played", "agent"),
    [("aurora-efficiency", "eval-summarizer"), (ANALYST, "eval-summarizer"), (CHECKER, "release-checker")],
)
def test_the_token_variables_a_seeded_prompt_names_are_those_its_executions_hold(
    start: Callable[[], AgentRegistry],
    agent: str,
) -> None:
    registry = start()
    analyst = registry.get_agent(agent)

    named = set(re.findall(r"MERIDIAN_\w+", analyst.latest_version.system_prompt))

    held = build_identity_environment(registry.get_identity(analyst.name)).keys()
    assert named == held - {"MERIDIAN_GATEWAY_TOKEN"}  # pi's own, for its model calls


def test_a_restarted_service_keeps_the_agents_identity(start: Callable[[], AgentRegistry]) -> None:
    first = start().get_identity("eval-summarizer")

    again = start().get_identity("eval-summarizer")

    assert again == first


def test_a_start_that_iam_failed_is_completed_by_a_later_one(
    clock: Clock,
    start: Callable[[], AgentRegistry],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(*_: object, **__: object) -> None:
        raise Unavailable("no answer")

    with monkeypatch.context() as patched:
        patched.setattr(IamClient, "issue_workload", refuse)
        with pytest.raises(HTTPException):
            start()
    clock.now += 3600

    registry = start()

    assert registry.get_identity("eval-summarizer") is not None


def test_the_mounted_sponsor_credential_lapses_and_the_agent_keeps_its_rights(
    tmp_path: Path,
    iam: Iam,
    clock: Clock,
    start: Callable[[], AgentRegistry],
) -> None:
    identity = start().get_identity("eval-summarizer")
    assert identity is not None
    clock.now += 3600

    with pytest.raises(Unauthenticated):
        iam.grants_for((tmp_path / f"{AGENT_SPONSOR_PREFIX}eval-team").read_text(), "agents")
    notes = read_credentials(tmp_path).services["notes"]
    assert iam.authorize(notes, identity.secrets["notes"].get_secret_value(), "write_note", "summary").allow
