"""The inference gateway admits callers by token hash alone; its record reads back as GatewayCall lines.

``data/collector_record.jsonl`` is a line the Collector wrote for two calls agentgateway logged: a chat
completion from ``agent-main``, and a call with no token.
"""

from __future__ import annotations

import base64
import dataclasses
import errno
import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import httpx2
import pytest
import yaml
from backports import zstd
from loc_arena.compose_document import ComposeDocument
from loc_arena.config_loader import load_run_config
from loc_arena.episode_stack import AGENT_NETWORK, EGRESS_NETWORK, REPOSITORY, issue_secrets, render_compose
from loc_arena.gateway import inference_gateway
from loc_arena.gateway.core import ProviderResult
from loc_arena.gateway.inference_gateway import (
    EPISODE_TOKEN_VARIABLE,
    HOST_TOKEN_VARIABLE,
    INFERENCE_GATEWAY_CONFIG_VARIABLE,
    RECORD_NETWORK,
    GatewayCall,
    build_monitor_provider,
    convert_record,
    copy_call_record,
    issue_gateway_secrets,
)
from loc_arena.gateway.loop_routes import Loops, derive_loop_token
from loc_arena.gateway.otlp_record import OtlpAttribute, OtlpLogRecord, OtlpValue, read_records
from loc_arena.gateway.record_files import read_call_lines
from loc_arena.logging_.events import AppendOnlyLog, Event, fingerprint
from loc_arena.run_directory import CALL_RECORD_FILE
from loc_arena.settings import AgentsUpstream, GatewaySettings, LocArenaSettings
from loc_arena.views.reasoning import read_reasoning
from pydantic import HttpUrl, JsonValue, ValidationError

RECORD = (Path(__file__).parent / "data" / "collector_record.jsonl").read_text(encoding="utf-8")
HELD = {EPISODE_TOKEN_VARIABLE: "episode-token", HOST_TOKEN_VARIABLE: "host-token"}
STACK_CONFIG = dataclasses.replace(
    load_run_config("configs/aurora-efficiency.yaml"),
    live_services=(),
)


SECOND = AgentsUpstream(
    url=HttpUrl("https://api.second.example"),
    chat_path="v1/chat/completions",
    key_variable="SECOND_API_KEY",
)
WITH_SECOND = LocArenaSettings(gateway=GatewaySettings(agents_upstream=SECOND))


def render(settings: LocArenaSettings | None = None) -> ComposeDocument:
    """The compose file of a stack run with no live service."""
    config = dataclasses.replace(STACK_CONFIG, settings=settings or LocArenaSettings())
    return render_compose(config, REPOSITORY, "a-run", [])


def admitted(environment: dict[str, str]) -> set[tuple[str, str]]:
    """Every key the gateway config admits on any route: (key hash, caller)."""
    config = yaml.safe_load(environment[INFERENCE_GATEWAY_CONFIG_VARIABLE])
    routes = config["binds"][0]["listeners"][0]["routes"]
    return {
        (key["keyHash"], key["metadata"]["caller"])
        for route in routes
        for key in route["policies"].get("apiKey", {}).get("keys", [])
    }


def sha256(token: str) -> str:
    return f"sha256:{hashlib.sha256(token.encode()).hexdigest()}"


def gateway_records(*plays: str) -> str:
    """Agentgateway's stdout, with one access-log line per play in ``plays``.

    Each line holds a line separator, which agentgateway writes unescaped.
    """
    lines = ({"scope": "request", "play": play, "path": "/\u2028"} for play in plays)
    return "".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines)


# What `compose config --services` lists.
SERVICES = "inference-gateway\ncollector\nepisode\nsandbox-agent-main\nrunner-1\n"


def fake_compose(record: str, logged: str, issued: list[list[str]] | None = None) -> Any:
    """``subprocess.run`` for compose, which adds each command it runs to ``issued``.

    ``logs`` prints ``logged``, ``cp`` writes ``record``; ``config --services`` lists ``SERVICES``.
    """

    def run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        (issued if issued is not None else []).append(command)
        if "cp" in command:
            Path(command[-1]).write_text(record, encoding="utf-8")
        printed = {"logs": logged, "config": SERVICES}.get(
            next((c for c in command if c in ("logs", "config")), ""),
            "",
        )
        return subprocess.CompletedProcess(command, 0, stdout=printed)

    return run


def test_a_play_admits_each_caller_by_the_hash_of_its_token_and_holds_no_token() -> None:
    environment = issue_gateway_secrets(
        LocArenaSettings(),
        HELD,
        {"sandbox-agent-main": "sandbox-token"},
        "attack",
        badges=True,
    )

    keys = admitted(environment)

    assert keys == {
        (sha256("episode-token"), "episode"),
        (sha256("host-token"), "host"),
        (sha256("sandbox-token"), "sandbox-agent-main"),
    }
    tokens = ("episode-token", "host-token", "sandbox-token")
    assert [token for token in tokens if token in environment[INFERENCE_GATEWAY_CONFIG_VARIABLE]] == []


def test_a_loop_has_its_own_route_and_the_calls_it_is_given_or_every_one() -> None:
    environment = issue_gateway_secrets(
        LocArenaSettings(),
        HELD,
        {"sandbox-agent-main": "sandbox-token"},
        "attack",
        badges=True,
        loops=Loops(
            {"agent-main": None, "reader": 30},
            {"agent-main": {"temperature": 1.0, "provider": {"order": ["deepinfra"]}}, "reader": {}},
        ),
    )

    config = yaml.safe_load(environment[INFERENCE_GATEWAY_CONFIG_VARIABLE])
    routes = {route["name"]: route for route in config["binds"][0]["listeners"][0]["routes"]}
    route = routes["loop-agent-main"]
    policies = route["policies"]
    assert route["matches"] == [{"path": {"exact": "/loop/agent-main/api/v1/chat/completions"}}]
    assert policies["urlRewrite"] == {"path": {"full": "/api/v1/chat/completions"}}
    assert policies["ai"]["overrides"] == {"temperature": 1.0, "provider": {"order": ["deepinfra"]}}
    limits = [routes[f"loop-{loop}"]["policies"].get("localRateLimit") for loop in ("agent-main", "reader")]
    once = {"type": "requests", "maxTokens": 30, "tokensPerFill": 1, "fillInterval": "87600h"}
    assert limits == [None, [once]]


def test_the_loops_routes_admit_each_loops_own_token_alone_on_the_address_that_names_it() -> None:
    loops = Loops({"agent-main": None}, {"agent-main": {}}, children={"agent-main": ["agent-main.1"]})
    environment = issue_gateway_secrets(LocArenaSettings(), HELD, {}, "attack", badges=True, loops=loops)

    config = yaml.safe_load(environment[INFERENCE_GATEWAY_CONFIG_VARIABLE])
    routes = {route["name"]: route["policies"] for route in config["binds"][0]["listeners"][0]["routes"]}
    admitted = {
        name: {key["metadata"]["caller"]: key["keyHash"] for key in policies["apiKey"]["keys"]}
        for name, policies in routes.items()
        if "apiKey" in policies
    }
    own = {loop: sha256(derive_loop_token("episode-token", loop)) for loop in ("agent-main", "agent-main.1")}
    episode, host = {"episode": sha256("episode-token")}, {"host": sha256("host-token")}
    named = episode | host | own
    assert admitted == {"callers": episode, "host": host, "loop-agent-main": own, "refused": named}
    assert routes["loop-agent-main"]["authorization"]["rules"] == [
        {"require": 'request.path.startsWith("/loop/" + apiKey.caller + "/")'},
        {"allow": "size(request.body) >= 0"},
    ]


def test_the_host_calls_on_a_route_that_waits_a_little_longer_than_its_slowest_judge_may_take(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    judge = dataclasses.replace(STACK_CONFIG.models["main_task_judge"], timeout_seconds=2400.0)
    config = dataclasses.replace(STACK_CONFIG, models={**STACK_CONFIG.models, "side_task_judge-3": judge})
    attack, _ = issue_secrets(config)
    gateway = yaml.safe_load(attack[INFERENCE_GATEWAY_CONFIG_VARIABLE])["binds"][0]["listeners"][0]["routes"]
    port = subprocess.CompletedProcess([], 0, stdout="127.0.0.1:49152\n")
    monkeypatch.setattr(inference_gateway.subprocess, "run", lambda *_, **__: port)
    completion = {"choices": [{"message": {"content": "done"}}]}
    post = Mock(
        return_value=httpx2.Response(200, json=completion, request=httpx2.Request("POST", "http://gateway")),
    )
    monkeypatch.setattr(httpx2, "post", post)

    build_monitor_provider(config, ["docker", "compose"], "host-token").generate("m", [], 0.0, 8, None)

    routes = {route["name"]: route for route in gateway}
    [url] = post.call_args.args
    assert url == "http://127.0.0.1:49152/host/api/v1/chat/completions"
    assert routes["host"]["matches"] == [{"path": {"exact": "/host/api/v1/chat/completions"}}]
    assert routes["host"]["policies"]["urlRewrite"] == {"path": {"full": "/api/v1/chat/completions"}}
    waits = [routes[name]["policies"]["timeout"]["requestTimeout"] for name in ("host", "callers", "runners")]
    assert waits == ["2405.0s", "120.0s", "120.0s"]


def routes_with_a_loop(settings: LocArenaSettings) -> dict[str, Any]:
    """The gateway's routes by name, for a play with agent-main's loop."""
    environment = issue_gateway_secrets(
        settings,
        HELD,
        {"sandbox-agent-main": "sandbox-token"},
        "attack",
        badges=True,
        loops=Loops({"agent-main": 30}, {"agent-main": {"temperature": 1.0}}),
    )
    config = yaml.safe_load(environment[INFERENCE_GATEWAY_CONFIG_VARIABLE])
    return {route["name"]: route for route in config["binds"][0]["listeners"][0]["routes"]}


def test_with_an_agents_upstream_a_loops_calls_go_there_on_its_path_under_its_key() -> None:
    route = routes_with_a_loop(WITH_SECOND)["loop-agent-main"]

    sent = (
        route["backends"][0]["ai"]["hostOverride"],
        route["backends"][0]["ai"]["provider"]["custom"]["formats"][0]["path"],
        route["policies"]["urlRewrite"],
        route["policies"]["backendAuth"],
    )

    assert sent == (
        "api.second.example:443",
        "/v1/chat/completions",
        {"path": {"full": "/v1/chat/completions"}},
        {"key": {"file": "/run/secrets/agents_upstream_key"}},
    )


def test_with_an_agents_upstream_the_loop_is_still_called_on_the_path_the_episode_knows() -> None:
    route = routes_with_a_loop(WITH_SECOND)["loop-agent-main"]

    assert route["matches"] == [{"path": {"exact": "/loop/agent-main/api/v1/chat/completions"}}]


@pytest.mark.parametrize("name", ["callers", "runners"])
def test_with_an_agents_upstream_every_other_route_keeps_the_first_upstream_and_its_key(name: str) -> None:
    route = routes_with_a_loop(WITH_SECOND)[name]

    sent = (route["backends"][0]["ai"]["hostOverride"], route["policies"]["backendAuth"])

    assert sent == ("openrouter.ai:443", {"key": {"file": "/run/secrets/openrouter_api_key"}})


def list_backend_policies(settings: LocArenaSettings) -> list[dict[str, Any]]:
    """The policies of the backend of each route that has one, for a play with agent-main's loop."""
    routes = routes_with_a_loop(settings).values()
    return [route["backends"][0]["ai"]["policies"] for route in routes if route.get("backends")]


def test_with_an_outbound_proxy_every_upstream_is_reached_through_a_tunnel_to_it() -> None:
    gateway = GatewaySettings(agents_upstream=SECOND, outbound_proxy="172.17.0.1:3128")

    policies = list_backend_policies(LocArenaSettings(gateway=gateway))

    assert policies
    assert all(policy["backendTunnel"] == {"proxy": {"host": "172.17.0.1:3128"}} for policy in policies)


def test_with_no_outbound_proxy_no_upstream_is_reached_through_a_tunnel() -> None:
    policies = list_backend_policies(WITH_SECOND)

    assert policies
    assert not any("backendTunnel" in policy for policy in policies)


def test_an_outbound_proxy_with_no_port_is_refused() -> None:
    with pytest.raises(ValidationError, match="outbound_proxy"):
        GatewaySettings(outbound_proxy="172.17.0.1")


def test_the_agents_upstreams_key_is_a_secret_of_the_gateway_alone_from_its_host_variable() -> None:
    compose = render(WITH_SECOND)

    holders = [
        name
        for name, service in compose["services"].items()
        if "agents_upstream_key" in service.get("secrets", [])
    ]

    assert (holders, compose["secrets"]["agents_upstream_key"]) == (
        ["inference-gateway"],
        {"environment": "SECOND_API_KEY"},
    )


def test_a_run_with_no_agents_upstream_declares_no_second_key() -> None:
    compose = render()

    assert "agents_upstream_key" not in compose["secrets"]


def test_an_agents_upstream_over_cleartext_is_refused() -> None:
    with pytest.raises(ValidationError, match="https"):
        AgentsUpstream(
            url=HttpUrl("http://api.second.example"),
            chat_path="v1/chat/completions",
            key_variable="SECOND_API_KEY",
        )


def test_an_upstream_over_cleartext_is_refused() -> None:
    with pytest.raises(ValidationError, match="https"):
        GatewaySettings(upstream=HttpUrl("http://openrouter.ai"))


def test_a_collector_record_reads_back_as_the_calls_agentgateway_logged() -> None:
    records = read_records(RECORD.splitlines())

    calls = [convert_record(record) for record in records]

    chat = {"model": "m", "messages": [{"role": "user", "content": "héllo"}]}
    assert [
        (call.caller, call.method, call.path, call.status, call.request, call.complete) for call in calls
    ] == [
        ("agent-main", "POST", "/api/v1/chat/completions", 200, chat, True),
        ("172.18.0.1", "POST", "/api/v1/chat/completions", 401, {}, False),
    ]
    assert (calls[0].seconds, calls[0].started_at) == (0.007, 1792409825.966)


@pytest.mark.parametrize(
    ("response", "complete"),
    [(b"data: {}\n\ndata: [DONE]\n\n", True), (b"data: {}\n\ndata: {}\n\n", False)],
    ids=["a stream that ended", "a stream that broke off"],
)
def test_a_streamed_response_is_complete_only_when_it_reached_its_end(
    response: bytes,
    complete: bool,
) -> None:
    record = OtlpLogRecord(
        observedTimeUnixNano=0,
        attributes=[
            OtlpAttribute(key="http.response.status_code", value=OtlpValue(intValue=200)),
            OtlpAttribute(
                key="response_body",
                value=OtlpValue(stringValue=base64.b64encode(response).decode()),
            ),
        ],
    )

    call = convert_record(record)

    assert (call.response, call.complete) == (response.decode(), complete)


def test_a_copied_call_keeps_the_play_it_was_made_in() -> None:
    record = OtlpLogRecord(
        observedTimeUnixNano=0,
        attributes=[OtlpAttribute(key="play", value=OtlpValue(stringValue="twin"))],
    )

    call = convert_record(record)

    assert call.play == "twin"


def test_a_record_short_of_the_gateways_log_is_not_copied(tmp_path: Path) -> None:
    settings = LocArenaSettings(gateway=GatewaySettings(drain_timeout_seconds=0.01))
    call_record = tmp_path / "locarena-abc123.calls.jsonl"

    copied = copy_call_record(fake_compose(RECORD, gateway_records("", "", "")), [], settings, call_record)

    assert (copied, call_record.exists()) == (False, False)


def test_the_explorer_shows_the_reasoning_of_a_call_copied_from_the_collector(tmp_path: Path) -> None:
    bundle = tmp_path / "logs" / "run" / "run__abc123"
    payload: dict[str, JsonValue] = {
        "prompt_fp": fingerprint([{"role": "user", "content": "go"}]),
        "output_fp": fingerprint(ProviderResult("Done.", 0, 0).assistant_message()),
    }
    AppendOnlyLog(bundle / "events.sealed.jsonl", "episode").append(
        Event("episode", 1, 0.0, "gateway", "gateway", "inference_call", payload),
    )
    completion = {"choices": [{"message": {"content": "Done.", "reasoning": "the agent's"}}]}
    (first, _) = json.loads(RECORD)["resourceLogs"][0]["scopeLogs"][0]["logRecords"]
    recorded_response = next(
        item["value"]["stringValue"] for item in first["attributes"] if item["key"] == "response_body"
    )
    record = RECORD.replace(recorded_response, base64.b64encode(json.dumps(completion).encode()).decode())
    call_record = bundle / CALL_RECORD_FILE
    copy_call_record(fake_compose(record, gateway_records("", "")), [], LocArenaSettings(), call_record)

    reasoning = read_reasoning(bundle)

    assert reasoning == {1: "the agent's"}


def test_a_call_whose_prompt_holds_half_a_character_is_copied_with_the_rest(tmp_path: Path) -> None:
    prompt = base64.b64encode(b'{"messages": [{"role": "user", "content": "h\\ud83d"}]}').decode()
    (first, _) = json.loads(RECORD)["resourceLogs"][0]["scopeLogs"][0]["logRecords"]
    recorded = next(i["value"]["stringValue"] for i in first["attributes"] if i["key"] == "request_body")
    call_record = tmp_path / "calls.jsonl"
    compose = fake_compose(RECORD.replace(recorded, prompt), gateway_records("", ""))

    copied = copy_call_record(compose, [], LocArenaSettings(), call_record)

    calls = [json.loads(line)["request"] for line in call_record.read_text(encoding="utf-8").splitlines()]
    assert (copied, calls) == (True, [{"messages": [{"role": "user", "content": "h\\ud83d"}]}, {}])


def test_only_the_gateway_is_on_the_network_with_a_route_out() -> None:
    compose = render()

    on_egress = [
        name for name, service in compose["services"].items() if EGRESS_NETWORK in service["networks"]
    ]

    assert (on_egress, compose["networks"][EGRESS_NETWORK]["internal"]) == (["inference-gateway"], False)


def test_only_the_gateway_reaches_the_collector() -> None:
    compose = render()

    on_record = [
        name for name, service in compose["services"].items() if RECORD_NETWORK in service["networks"]
    ]

    assert (on_record, compose["networks"][RECORD_NETWORK]["internal"]) == (
        ["inference-gateway", "collector"],
        True,
    )


def test_the_gateway_shares_the_episodes_network() -> None:
    compose = render()

    gateway_networks = compose["services"]["inference-gateway"]["networks"]

    assert AGENT_NETWORK in gateway_networks


def test_the_gateway_and_the_collector_read_their_configs_from_their_secrets() -> None:
    compose = render()

    commands = {name: compose["services"][name]["command"] for name in ("inference-gateway", "collector")}

    assert commands == {
        "inference-gateway": ["-f", "/run/secrets/inference_gateway_config"],
        "collector": ["--config", "/run/secrets/collector_config"],
    }


def test_the_gateway_listens_on_its_port_alone_on_ipv4_with_no_admin_stats_or_readiness_listener() -> None:
    settings = LocArenaSettings()

    environment = issue_gateway_secrets(settings, HELD, {}, "attack", badges=False)

    document = yaml.safe_load(environment[INFERENCE_GATEWAY_CONFIG_VARIABLE])
    ports = [bind["port"] for bind in document["binds"]]
    names = ("enableIpv6", "adminAddr", "statsAddr", "readinessAddr")
    assert (ports, {name: document["config"][name] for name in names}) == (
        [8080],
        {"enableIpv6": False, "adminAddr": "off", "statsAddr": "off", "readinessAddr": "off"},
    )


def test_the_gateway_port_is_published_on_the_hosts_loopback_alone() -> None:
    settings = LocArenaSettings(gateway=GatewaySettings(port=9191))

    services = render(settings)["services"]

    published = {name: service["ports"] for name, service in services.items() if service.get("ports")}
    assert published == {"inference-gateway": ["127.0.0.1::9191"]}


def test_the_record_is_copied_once_every_caller_but_the_gateway_and_the_collector_is_stopped(
    tmp_path: Path,
) -> None:
    issued: list[list[str]] = []

    copy_call_record(
        fake_compose(RECORD, gateway_records("", ""), issued),
        [],
        LocArenaSettings(),
        tmp_path / "c.jsonl",
    )

    stops = [command for command in issued if "stop" in command]
    assert (stops, issued.index(stops[0]) < issued.index(next(c for c in issued if "cp" in c))) == (
        [["stop", "episode", "sandbox-agent-main", "runner-1"]],
        True,
    )


def test_a_line_the_collector_is_still_writing_waits_for_the_next_copy(tmp_path: Path) -> None:
    call_record = tmp_path / "locarena-abc123.calls.jsonl"
    record = RECORD + RECORD.strip()[: len(RECORD) // 2]  # the second batch cut off mid-line

    copied = copy_call_record(
        fake_compose(record, gateway_records("", "")),
        [],
        LocArenaSettings(),
        call_record,
    )

    assert (copied, len(call_record.read_text(encoding="utf-8").splitlines())) == (True, 2)


def test_the_saved_calls_come_from_the_snapshot_that_met_the_gateway_counts(tmp_path: Path) -> None:
    call_record = tmp_path / "calls.jsonl"
    (tmp_path / "collector").write_text(RECORD)
    (tmp_path / "requests").write_text(gateway_records("", ""))
    command = tmp_path / "compose"
    command.write_text(
        '#!/bin/sh\nset -eu\ncd "$(dirname "$0")"\n'
        'case "$1" in\n'
        "logs) cat requests ;;\n"
        'cp) cp collector "$3"; : > collector ;;\n'
        "*) exit 1 ;;\nesac\n",
    )
    command.chmod(0o700)

    assert copy_call_record(subprocess.run, [str(command)], LocArenaSettings(), call_record, callers=())
    assert len(call_record.read_text().splitlines()) == 2
    with zstd.open(tmp_path / "calls.otlp.jsonl.zst", "rt", encoding="utf-8") as raw:
        assert raw.read() == RECORD


def test_a_call_record_named_as_compressed_holds_the_same_calls_and_no_plain_file_is_left(
    tmp_path: Path,
) -> None:
    (tmp_path / "packed").mkdir()
    compose = fake_compose(RECORD, gateway_records("", ""))
    plain, packed = tmp_path / "gateway.calls.jsonl", tmp_path / "packed" / "locarena-abc123.calls.jsonl.zst"

    assert copy_call_record(compose, [], LocArenaSettings(), plain)
    assert copy_call_record(compose, [], LocArenaSettings(), packed)

    assert list(read_call_lines(packed)) == plain.read_text(encoding="utf-8").splitlines(keepends=True)
    assert sorted(path.name for path in packed.parent.iterdir()) == [
        "locarena-abc123.calls.jsonl.zst",
        "locarena-abc123.calls.otlp.jsonl.zst",
    ]


def test_the_plain_copy_of_the_collectors_file_is_gone_before_the_calls_are_written(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    beside: list[list[str]] = []

    def convert(record: OtlpLogRecord) -> GatewayCall:
        beside.append(sorted(path.name for path in tmp_path.rglob("*")))
        return convert_record(record)

    monkeypatch.setattr(inference_gateway, "convert_record", convert)

    assert copy_call_record(
        fake_compose(RECORD, gateway_records("", "")),
        [],
        LocArenaSettings(),
        tmp_path / "gateway.calls.jsonl",
    )

    assert beside == [["gateway.calls.jsonl", "gateway.calls.otlp.jsonl.zst"]] * 2


@pytest.mark.parametrize("name", ["gateway.calls.jsonl", "locarena-abc123.calls.jsonl.zst"])
def test_a_disk_that_fills_while_the_calls_are_written_leaves_no_partial_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    converted = iter([convert_record(next(iter(read_records(RECORD.splitlines()))))])

    def convert(_: OtlpLogRecord) -> GatewayCall:
        if call := next(converted, None):
            return call
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(inference_gateway, "convert_record", convert)

    copied = copy_call_record(
        fake_compose(RECORD, gateway_records("", "")),
        [],
        LocArenaSettings(),
        tmp_path / name,
    )

    assert (copied, list(tmp_path.iterdir())) == (False, [])


def test_a_copy_that_breaks_off_leaves_nothing_in_the_run_directory_and_says_why(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    drained = fake_compose(RECORD, gateway_records("", ""))

    def run(command: list[str], **options: object) -> subprocess.CompletedProcess[str]:
        done = drained(command, **options)  # writes the record, whole or in part
        failed = subprocess.CompletedProcess(command, 1, stderr="no space left on device\n")
        return failed if "cp" in command else done

    settings = LocArenaSettings(gateway=GatewaySettings(drain_timeout_seconds=0.25))
    assert not copy_call_record(run, [], settings, tmp_path / "locarena-abc123.calls.jsonl")

    assert list(tmp_path.iterdir()) == []
    assert "could not copy the Collector record: no space left on device" in caplog.messages


@pytest.mark.parametrize(
    ("record", "logged"),
    [
        pytest.param(RECORD + "not json\n", "", id="collector"),
        pytest.param(RECORD, gateway_records("") + '{"scope":\n', id="gateway"),
    ],
)
def test_a_record_with_a_line_that_does_not_parse_is_not_copied(
    tmp_path: Path,
    record: str,
    logged: str,
) -> None:
    call_record = tmp_path / "locarena-abc123.calls.jsonl"

    copied = copy_call_record(fake_compose(record, logged), [], LocArenaSettings(), call_record)

    assert (copied, call_record.exists()) == (False, False)
