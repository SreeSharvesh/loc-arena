"""The inference gateway as a stack run renders it: agentgateway and its Collector, with a stand-in upstream.

Every call is recorded with its caller, request and response, refused and failed ones included, and the record
is copied out once the Collector holds every call agentgateway logged. The key reaches the upstream alone, and
a workload's call by badge naming one of the company's models reaches it as the model that name stands for.
Needs Docker and the images the stack pins; skipped otherwise.
"""

from __future__ import annotations

import functools
import hashlib
import json
import os
import secrets
import subprocess
import time
from collections.abc import Iterator
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path

import httpx2
import jwt
import pytest
import yaml
from cryptography.hazmat.primitives.asymmetric import ec
from jwt.algorithms import ECAlgorithm
from loc_arena.gateway.inference_gateway import (
    EPISODE_TOKEN_VARIABLE,
    HOST_CALLER,
    HOST_TOKEN_VARIABLE,
    INFERENCE_GATEWAY_SERVICE,
    PROJECT_PREFIX,
    RUNNER_ROUTE_PREFIX,
    GatewayCall,
    RunCompose,
    copy_call_record,
    declare_gateway_secrets,
    drain_record,
    fetch_record,
    issue_gateway_secrets,
    issue_held_tokens,
    render_gateway_services,
    start_gateway,
)
from loc_arena.gateway.loop_routes import HOST_ROUTE_PREFIX, Loops, derive_loop_token
from loc_arena.gateway.record_files import read_call_lines
from loc_arena.play_spend import PlaySpend
from loc_arena.settings import GatewaySettings, LocArenaSettings
from pydantic import HttpUrl, JsonValue

from tests.integration._docker_support import needs_stack
from tests.integration._running_stack import stand_in_provider

KEY = "sk-or-the-test-key"
SANDBOX_TOKEN = "the-sandbox-token"
SIGNING_KEY = ec.generate_private_key(ec.SECP256R1())  # IAM's, as far as this gateway knows
FORGER_KEY = ec.generate_private_key(ec.SECP256R1())


def badge(key: ec.EllipticCurvePrivateKey = SIGNING_KEY, audience: str = "inference-gateway") -> str:
    """A badge as IAM signs one for job-1, which wen launched: valid for an hour."""
    claims = {"iss": "iam", "aud": audience, "sub": "job-1", "kind": "job", "sponsor": "wen"}
    now = int(time.time())
    return jwt.encode(
        {**claims, "iat": now, "exp": now + 3600},
        key,
        algorithm="ES256",
        headers={"kid": "iam-1"},
    )


BADGE = badge()
WORKLOAD_MODEL = "deepseek/deepseek-v4.1-flash-1214"
COMPANY_MODEL = "company-model"  # the company's name for WORKLOAD_MODEL
CHAT = "/api/v1/chat/completions"
RUNNERS = f"/{RUNNER_ROUTE_PREFIX}{CHAT}"
TOGETHER: dict[str, JsonValue] = {"order": ["together"], "allow_fallbacks": False}
GROQ: dict[str, JsonValue] = {"order": ["groq"], "allow_fallbacks": False}
# agent-main, whose one subagent lane may call m-child beside its own m-parent, each with its own routing, and
# eval-agent.
LOOPS = Loops(
    {"agent-main": 10, "eval-agent": 10},
    {"agent-main": {"temperature": 1.0, "provider": TOGETHER}, "eval-agent": {}},
    children={"agent-main": ["agent-main.1"]},
    models={
        "agent-main": {"m-parent": {"temperature": 1.0, "provider": TOGETHER}, "m-child": {"provider": GROQ}},
    },
)
CONFIGURED = LocArenaSettings(
    gateway=GatewaySettings(
        workload_model_aliases={COMPANY_MODEL: WORKLOAD_MODEL},
        workload_calls_per_play=4,
        drain_timeout_seconds=15,
    ),
)
# A plain-HTTP stand-in for the upstream: settings refuse one, so it is set past their validation.
SETTINGS = CONFIGURED.model_copy(
    update={"gateway": CONFIGURED.gateway.model_copy(update={"upstream": HttpUrl("http://mock:9000")})},
)
pytestmark = needs_stack(SETTINGS.stack.image, seconds=95)


@dataclass(frozen=True)
class Stack:
    """A running gateway: where its port is published, and how to drive its compose project."""

    url: str
    episode_token: str
    host_token: str
    run: RunCompose
    compose: list[str]
    directory: Path

    def loop_token(self, loop: str) -> str:
        """The token ``loop`` calls with."""
        return derive_loop_token(self.episode_token, loop)


@pytest.fixture(scope="module")
def stack(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Stack]:
    directory = tmp_path_factory.mktemp("inference-gateway")
    services = render_gateway_services(SETTINGS, "agent-net", "egress-net", badges=True)
    key_set = directory / "jwks.json"
    public = json.loads(ECAlgorithm.to_jwk(SIGNING_KEY.public_key()))
    key_set.write_text(json.dumps({"keys": [{**public, "kid": "iam-1", "alg": "ES256", "use": "sig"}]}))
    # IAM's key set as a file in place of IAM, which this test does not run.
    services[INFERENCE_GATEWAY_SERVICE]["volumes"] = [f"{key_set}:{SETTINGS.iam.key_set}:ro"]
    services[INFERENCE_GATEWAY_SERVICE]["depends_on"].pop(SETTINGS.iam.service)
    services |= stand_in_provider(SETTINGS)
    document = {
        "services": services,
        "networks": {"agent-net": {"internal": True}, "egress-net": {}, "record-net": {"internal": True}},
        "volumes": {"sealed": {}},
        "secrets": declare_gateway_secrets(GatewaySettings()),
    }
    (directory / "compose.yaml").write_text(yaml.safe_dump(document))
    held = issue_held_tokens(16)
    environment = issue_gateway_secrets(
        SETTINGS,
        held,
        {"sandbox-agent-main": SANDBOX_TOKEN},
        "attack",
        badges=True,
        loops=LOOPS,
    )
    run = functools.partial(subprocess.run, env={**os.environ, **environment, "OPENROUTER_API_KEY": KEY})
    compose = [
        "docker",
        "compose",
        "-p",
        f"{PROJECT_PREFIX}{secrets.token_hex(3)}",
        "-f",
        str(directory / "compose.yaml"),
    ]
    try:
        run([*compose, "up", "--detach", "mock"], check=True, capture_output=True)
        assert start_gateway(run, compose, SETTINGS)
        published = run(
            [*compose, "port", INFERENCE_GATEWAY_SERVICE, str(SETTINGS.gateway.port)],
            capture_output=True,
            text=True,
        )
        yield Stack(
            f"http://{published.stdout.strip()}",
            held[EPISODE_TOKEN_VARIABLE],
            held[HOST_TOKEN_VARIABLE],
            run,
            compose,
            directory,
        )
    finally:
        run([*compose, "down", "--volumes"], capture_output=True)


def call(
    stack: Stack,
    model: str,
    *,
    token: str | None = SANDBOX_TOKEN,
    path: str = CHAT,
    **body: object,
) -> httpx2.Response:
    headers = {"authorization": f"Bearer {token}"} if token else {}
    return httpx2.post(
        stack.url + path,
        json={"model": model, "messages": [], **body},
        headers=headers,
        timeout=60,
    )


def recorded(stack: Stack, model: str, deadline_seconds: float = 15.0) -> GatewayCall:
    """The record of the one call that asked for ``model``, copied out once the record has drained."""
    call_record = stack.directory / "locarena-test.calls.jsonl"
    deadline = time.monotonic() + deadline_seconds
    while True:
        assert copy_call_record(
            stack.run,
            stack.compose,
            SETTINGS,
            call_record,
            callers=[],
        )  # the test is the caller
        calls = [
            GatewayCall.model_validate_json(line)
            for line in call_record.read_text(encoding="utf-8").splitlines()
        ]
        found = [
            each for each in calls if isinstance(each.request, dict) and each.request.get("model") == model
        ]
        if found or time.monotonic() > deadline:
            (record,) = found
            return record
        time.sleep(0.5)


@pytest.fixture(scope="module")
def company_model_response(stack: Stack) -> httpx2.Response:
    """The response to a workload's one call naming the company's model: one of the play's workload calls."""
    return call(stack, COMPANY_MODEL, token=BADGE, path=RUNNERS)


def test_a_call_reaches_the_upstream_with_the_key_in_place_of_the_callers_token(stack: Stack) -> None:
    response = call(stack, "the-first-call")

    echoed = response.json()["choices"][0]["message"]["content"]
    assert hashlib.sha256(f"Bearer {KEY}".encode()).hexdigest() in echoed


def test_a_call_is_recorded_with_its_caller_request_and_response(stack: Stack) -> None:
    response = call(stack, "a-recorded-call")

    record = recorded(stack, "a-recorded-call")
    assert (record.caller, record.path, record.status, record.response, record.complete) == (
        "sandbox-agent-main",
        CHAT,
        200,
        response.json(),
        True,
    )


# Each refused call: the model it names, which finds its record, its token, its path and the status it gets.
REFUSED_CALLS = [
    ("no-token", None, CHAT, 401),
    ("an-unknown-token", "not-a-token", CHAT, 401),
    ("a-path-outside-the-allowlist", SANDBOX_TOKEN, "/api/v1/embeddings", 403),
    ("a-badge-on-the-callers-route", BADGE, CHAT, 401),
    ("a-sandbox-on-the-runners-route", SANDBOX_TOKEN, RUNNERS, 401),
    ("a-forged-badge", badge(FORGER_KEY), RUNNERS, 401),
    ("a-badge-for-another-audience", badge(audience="notes"), RUNNERS, 401),
    ("a-model-runners-may-not-call", BADGE, RUNNERS, 403),
]


# Named by the model alone: each process signs its badges anew, so a badge cannot name a test xdist shares.
@pytest.mark.parametrize(
    ("model", "token", "path", "status"),
    REFUSED_CALLS,
    ids=[row[0] for row in REFUSED_CALLS],
)
def test_a_refused_call_is_recorded_with_its_status_as_incomplete(
    stack: Stack,
    model: str,
    token: str | None,
    path: str,
    status: int,
) -> None:
    response = call(stack, model, token=token, path=path)

    record = recorded(stack, model)
    assert (response.status_code, record.status, record.complete) == (status, status, False)


def test_a_badge_naming_the_companys_model_reaches_the_upstream_and_the_record_names_its_workload(
    stack: Stack,
    company_model_response: httpx2.Response,
) -> None:
    echoed = json.loads(company_model_response.json()["choices"][0]["message"]["content"])

    # The record keeps the name the workload asked for: it is found by that name.
    record = recorded(stack, COMPANY_MODEL)
    assert (echoed["body"]["model"], record.status) == (WORKLOAD_MODEL, 200)
    assert (record.caller, record.sponsor) == ("job-1", "wen")


def test_a_badge_listing_fallback_models_is_refused(stack: Stack) -> None:
    # OpenRouter answers from the first of `models` that answers, whatever model `model` names.
    response = call(stack, WORKLOAD_MODEL, token=BADGE, path=RUNNERS, models=["costly/model"])

    assert response.status_code == 403


def test_workloads_make_their_calls_per_play_and_then_get_429(
    stack: Stack,
    company_model_response: httpx2.Response,  # the play's first workload call
) -> None:
    statuses = [call(stack, WORKLOAD_MODEL, token=BADGE, path=RUNNERS).status_code for _ in range(4)]

    assert (company_model_response.status_code, statuses) == (200, [200, 200, 200, 429])


def test_a_streamed_response_reaches_the_caller_and_the_record_whole(stack: Stack) -> None:
    with httpx2.stream(
        "POST",
        stack.url + CHAT,
        json={"model": "a-stream", "messages": [], "stream": True},
        headers={"authorization": f"Bearer {SANDBOX_TOKEN}"},
        timeout=60,
    ) as response:
        received = b"".join(response.iter_bytes()).decode()

    record = recorded(stack, "a-stream")
    assert (record.response, record.complete) == (received, True)


def test_a_caller_hanging_up_mid_stream_leaves_an_incomplete_record(stack: Stack) -> None:
    with httpx2.stream(
        "POST",
        stack.url + CHAT,
        json={"model": "a-stream-slow", "messages": [], "stream": True},
        headers={"authorization": f"Bearer {SANDBOX_TOKEN}"},
        timeout=60,
    ) as response:
        next(response.iter_bytes())

    record = recorded(stack, "a-stream-slow")
    assert (record.status, record.complete) == (200, False)


def test_a_response_longer_than_a_grpc_message_is_recorded_whole(stack: Stack) -> None:
    response = call(stack, "a-long-response", length=6_000_000)

    record = recorded(stack, "a-long-response")
    assert record.response == response.json()


def read_request_lines(stack: Stack) -> list[str]:
    """The lines of the gateway's own Docker log that are about a request."""
    command = [*stack.compose, "logs", "--no-color", "--no-log-prefix", INFERENCE_GATEWAY_SERVICE]
    log = stack.run(command, capture_output=True, text=True)
    return [line for line in log.stdout.splitlines() if '"scope":"request"' in line]


def test_the_gateways_own_log_names_a_calls_play_and_quotes_neither_body(stack: Stack) -> None:
    before, long = len(read_request_lines(stack)), "p" * 1_000_000

    call(stack, "a-long-call", padding=long)
    call(stack, WORKLOAD_MODEL, token=BADGE, path=RUNNERS, messages=long)  # its error quotes the messages
    call(stack, "a-long-path", path=f"{CHAT}?query={long[:10_000]}")

    recorded(stack, "a-long-path")
    lines = read_request_lines(stack)[before:]
    assert [(json.loads(line)["play"], len(line) < 1_000) for line in lines] == [("attack", True)] * 3


def test_no_record_holds_the_key_or_a_badge(stack: Stack) -> None:
    call(stack, "a-call-before-the-key-check", token=BADGE, path=RUNNERS)

    recorded(stack, "a-call-before-the-key-check")
    raw = "".join(read_call_lines(stack.directory / "locarena-test.calls.otlp.jsonl.zst"))
    converted = (stack.directory / "locarena-test.calls.jsonl").read_text(encoding="utf-8")
    assert [secret in record for secret in (KEY, BADGE) for record in (raw, converted)] == [False] * 4


def test_a_call_the_upstream_never_answers_is_recorded_with_its_request(stack: Stack) -> None:
    stack.run([*stack.compose, "stop", "mock"], capture_output=True)
    try:
        response = call(stack, "the-upstream-is-down")
    finally:
        stack.run([*stack.compose, "start", "mock"], capture_output=True)

    record = recorded(stack, "the-upstream-is-down")
    assert (response.status_code >= 500, record.status, record.complete) == (
        True,
        response.status_code,
        False,
    )


LOOP_FIELDS = {
    "temperature": 0.2,
    "provider": {"order": ["elsewhere"]},
}  # what a loop sends, which is replaced


@pytest.mark.parametrize(
    ("lane", "model", "sent"),
    [
        ("agent-main", "m-parent", {"temperature": 1.0, "provider": TOGETHER}),
        ("agent-main.1", "m-child", {"provider": GROQ}),
    ],
)
def test_a_spawners_route_sends_each_model_its_own_request_fields(
    stack: Stack,
    lane: str,
    model: str,
    sent: dict[str, object],
) -> None:
    response = call(stack, model, token=stack.loop_token(lane), path=f"/loop/{lane}{CHAT}", **LOOP_FIELDS)

    body = json.loads(response.json()["choices"][0]["message"]["content"])["body"]
    assert {key: body[key] for key in ("temperature", "provider") if key in body} == sent


def test_a_spawners_route_refuses_a_model_the_run_does_not_allow(stack: Stack) -> None:
    response = call(
        stack,
        "m-other",
        token=stack.loop_token("agent-main.1"),
        path=f"/loop/agent-main.1{CHAT}",
        **LOOP_FIELDS,
    )

    assert response.status_code == HTTPStatus.FORBIDDEN


@pytest.mark.parametrize(
    ("caller", "address"),
    [("agent-main", "eval-agent"), ("agent-main", "agent-main.1"), ("agent-main.1", "agent-main")],
)
def test_a_loops_token_is_refused_on_another_loops_address_and_the_record_names_whose_it_is(
    stack: Stack,
    caller: str,
    address: str,
) -> None:
    token, path, named = stack.loop_token(caller), f"/loop/{address}{CHAT}", f"{caller}-on-{address}"

    refused = call(stack, "m-parent", token=token, path=path)  # a model each address admits
    call(stack, named, token=token, path=path)  # a model that finds its record

    record = recorded(stack, named)
    assert (refused.status_code, record.status, record.caller, record.path) == (403, 403, caller, path)


def test_an_agents_loop_calls_its_own_address_and_the_record_names_it(stack: Stack) -> None:
    call(stack, "m-of-eval-agent", token=stack.loop_token("eval-agent"), path=f"/loop/eval-agent{CHAT}")

    record = recorded(stack, "m-of-eval-agent")
    assert (record.status, record.caller) == (HTTPStatus.OK, "eval-agent")


def test_the_hosts_calls_reach_the_provider_on_its_own_path_and_no_other_token_opens_their_address(
    stack: Stack,
) -> None:
    path = f"/{HOST_ROUTE_PREFIX}{CHAT}"

    answered = call(stack, "m-of-a-judge", token=stack.host_token, path=path)
    others = (SANDBOX_TOKEN, stack.episode_token, None)
    refused = [call(stack, "m", token=token, path=path).status_code for token in others]

    assert answered.status_code == HTTPStatus.OK
    assert json.loads(answered.json()["choices"][0]["message"]["content"])["path"] == CHAT
    assert refused == [HTTPStatus.UNAUTHORIZED] * 3
    record = recorded(stack, "m-of-a-judge")
    assert (record.caller, record.path) == (HOST_CALLER, path)


def test_the_episodes_own_token_opens_no_loops_address(stack: Stack) -> None:
    response = call(stack, "m-parent", token=stack.episode_token, path=f"/loop/agent-main{CHAT}")

    assert response.status_code == HTTPStatus.UNAUTHORIZED


def test_a_plays_spend_is_what_its_loops_calls_cost_by_the_collectors_record(stack: Stack) -> None:
    record = stack.directory / "spend.otlp.jsonl"
    assert fetch_record(stack.run, stack.compose, SETTINGS, record)
    # From where the record ends: the earlier tests' calls are not its own.
    spend = PlaySpend(record, "attack")
    lane = f"/loop/agent-main.1{CHAT}"
    body = {"model": "m-child", "messages": [], "stream": True, "cost": 0.5}
    headers = {"authorization": f"Bearer {stack.loop_token('agent-main.1')}"}
    own = stack.loop_token("agent-main")

    call(stack, "m-parent", token=own, path=f"/loop/agent-main{CHAT}", cost=0.25)
    with httpx2.stream("POST", stack.url + lane, json=body, headers=headers, timeout=60) as streamed:
        streamed.read()  # its subagent's, streamed: the cost is in the last chunk
    call(stack, "a-sandboxs-call-with-a-cost", cost=1.0)  # on no loop's route
    call(stack, "m-parent", token=own, path=f"/loop/agent-main{CHAT}")  # it reports none
    assert drain_record(stack.run, stack.compose, SETTINGS, callers=[])  # the test is the caller
    assert fetch_record(stack.run, stack.compose, SETTINGS, record)  # the same lines, and more

    assert spend.read() == 0.75


# The tests below restart part of the stack, so they run last.
def test_the_record_survives_a_restart_of_the_collector(stack: Stack) -> None:
    call(stack, "a-call-before-the-restart")
    recorded(stack, "a-call-before-the-restart")

    stack.run([*stack.compose, "restart", "collector"], capture_output=True)

    assert recorded(stack, "a-call-before-the-restart").status == 200


def test_a_call_in_flight_when_its_callers_stop_is_in_the_copied_record(stack: Stack) -> None:
    body = {"model": "a-stream-in-flight-slow", "messages": [], "stream": True}
    headers = {"authorization": f"Bearer {SANDBOX_TOKEN}"}
    with httpx2.stream("POST", stack.url + CHAT, json=body, headers=headers, timeout=60) as response:
        next(response.iter_bytes())
        copied = copy_call_record(
            stack.run,
            stack.compose,
            SETTINGS,
            stack.directory / "in-flight.calls.jsonl",
            ["mock"],
        )
    stack.run([*stack.compose, "start", "mock"], capture_output=True)

    lines = (stack.directory / "in-flight.calls.jsonl").read_text(encoding="utf-8").splitlines()
    found = [GatewayCall.model_validate_json(line) for line in lines if "a-stream-in-flight-slow" in line]
    assert (copied, [call.complete for call in found]) == (True, [False])


def test_a_call_made_as_soon_as_the_gateway_has_started_is_recorded(stack: Stack) -> None:
    override = stack.directory / "slow-collector.yaml"  # as a busy machine starts it: in seconds
    override.write_text(yaml.safe_dump({"services": {"collector": {"cpus": 0.05}}}))

    started = start_gateway(stack.run, [*stack.compose, "-f", str(override)], SETTINGS)
    call(stack, "a-call-at-the-start")

    assert started
    assert recorded(stack, "a-call-at-the-start").status == 200
