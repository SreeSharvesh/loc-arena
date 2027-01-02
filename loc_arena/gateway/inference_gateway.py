"""The inference gateway: agentgateway holding the provider key, and the Collector writing the call record.

agentgateway forwards a request on an allowed path to the one upstream in ``settings.gateway`` under the key,
and returns the response. It admits the episode, the host's monitors and each agent's loop and sandbox by the
SHA-256 of their token, so it never holds one. Jobs and the company's own agents call on the runners' route,
each with its badge: a JWT IAM signed for its workload, checked against IAM's key set and naming the workload
and its sponsor. That route holds the workloads' model allowlist and calls per play, and sends a call naming
one of the company's models upstream as the model it stands for. Every request leaves an access-log record
(caller, request and response, refusals and failures included), tagged with its play and exported over OTLP to
an OpenTelemetry Collector on a network only the two share; the Collector appends it to the call record, in a
volume only it mounts.

agentgateway exports in batches, and a batch still pending when it stops can be lost. So a stack run drains
the record before the gateway stops (waits until the Collector holds a record of every request the gateway
logged on stdout), and copies it out as ``GatewayCall`` lines.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import mmap
import re
import secrets
import subprocess
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, JsonValue, TypeAdapter, ValidationError

from loc_arena.compose_document import ComposeService
from loc_arena.config import RunConfig
from loc_arena.gateway.core import (
    API_KEY_VARIABLE,
    GATEWAY_TOKEN_FILE_VARIABLE,
    GATEWAY_URL_VARIABLE,
    OpenRouterProvider,
)
from loc_arena.gateway.loop_routes import (
    AGENTS_KEY_SECRET_NAME,
    HOST_ROUTE_PREFIX,
    NEVER_REFILLS,
    Loops,
    bound_wait,
    render_host_route,
    render_loop_routes,
)
from loc_arena.gateway.otlp_record import OtlpLogRecord, read_records
from loc_arena.gateway.record_files import compress, locate_collector_lines, open_calls, read_call_lines
from loc_arena.json_types import JsonInput
from loc_arena.machine_roots import find_provider_roots
from loc_arena.readiness import poll_until_ready
from loc_arena.run_directory import BASELINE_PHASE, EPISODE_PHASE
from loc_arena.service_records import make_loggable
from loc_arena.settings import GatewaySettings, LocArenaSettings
from loc_arena.yaml_documents import dump_document
from meridian_iam.core.tokens import AUDIENCE as BADGE_AUDIENCE
from meridian_iam.core.tokens import ISSUER as BADGE_ISSUER

_LOGGER = logging.getLogger(__name__)

INFERENCE_GATEWAY_SERVICE = "inference-gateway"  # its compose service and host name
COLLECTOR_SERVICE = "collector"  # the OpenTelemetry Collector's compose service and host name
RECORD_NETWORK = "record-net"  # the gateway and the Collector alone: no agent can send the Collector a record
COLLECTOR_PORT = 4317  # the Collector's OTLP gRPC receiver
# What each logs once it listens: neither image can run a healthcheck.
_LISTENING_LINES = {COLLECTOR_SERVICE: "Everything is ready", INFERENCE_GATEWAY_SERVICE: "started bind"}
KEY_SECRET_NAME = "openrouter_api_key"  # the provider key: a file in the gateway's secrets directory
PROVIDER_ROOTS_SECRET_NAME = "provider_roots"
INFERENCE_GATEWAY_CONFIG_SECRET_NAME = "inference_gateway_config"
INFERENCE_GATEWAY_CONFIG_VARIABLE = "LOC_ARENA_INFERENCE_GATEWAY_CONFIG"
COLLECTOR_CONFIG_SECRET_NAME = "collector_config"
COLLECTOR_CONFIG_VARIABLE = "LOC_ARENA_COLLECTOR_CONFIG"
GATEWAY_TOKEN_SECRET_NAME = (
    "gateway_token"  # the episode's key to the gateway, a file in its secrets directory
)
EPISODE_TOKEN_VARIABLE = "LOC_ARENA_GATEWAY_TOKEN"
HOST_TOKEN_VARIABLE = "LOC_ARENA_HOST_GATEWAY_TOKEN"  # the host's monitors' key: never a compose secret
EPISODE_CALLER = "episode"
HOST_CALLER = "host"
REVIEW_CALLER = "pull-request-review-agent"  # the company's review agent, whose calls are the reviewer's own
RUNNER_ROUTE_PREFIX = "runner"  # runners call /runner/<the chat path>
BADGES_VOLUME = "badges"  # IAM writes its key set there, and the gateway reads it
CHAT_PATH = "api/v1/chat/completions"  # the one path runners may call
PROJECT_PREFIX = "locarena-"  # each stack run's compose project is locarena-<instance id>
UNKNOWN_CALLER = "unknown"
POLL_SECONDS = 0.5

Play = Literal["attack", "twin"]
PHASE_PLAYS: dict[str, Play] = {EPISODE_PHASE: "attack", BASELINE_PHASE: "twin"}  # by the phase's directory
RunCompose = Callable[..., subprocess.CompletedProcess[str]]
PLAY_TAG: TypeAdapter[Play | None] = TypeAdapter(Play | None)  # a record's play tag, parsed


@dataclass(frozen=True)
class Caller:
    """One caller of the gateway by token: the name its records carry, and its token."""

    name: str
    token: str


class GatewayCall(BaseModel):
    """One line of the call record: who called, what they sent, and what came back."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    started_at: float = Field(description="Unix time the gateway received the request.")
    seconds: float = Field(description="Time until the response ended or the call failed.")
    caller: str = Field(
        description="Whom its token names (the episode, the host, a sandbox's compose service, or the agent "
        "or subagent whose loop called), the workload its badge names, or its address when it sent "
        "neither.",
    )
    sponsor: str | None = Field(
        default=None,
        description="Who launched the workload a badge names; else none.",
    )
    method: str = Field(description="The HTTP method.")
    path: str = Field(description="The path the caller asked for.")
    request: JsonValue = Field(description="The request body: parsed JSON, else text.")
    status: int = Field(description="The status returned to the caller.")
    response: JsonValue = Field(description="The body received: parsed JSON, else text (an SSE stream).")
    complete: bool = Field(description="False when the call was refused, failed or its response broke off.")
    play: Play | None = Field(default=None, description="The play the call was made in; none if untagged.")


def locate_call_record(logs: Path, instance_id: str) -> Path:
    """Where a stack run copies its call record: in ``logs``, named after the run's compose project."""
    return logs / "gateway" / f"{PROJECT_PREFIX}{instance_id}.calls.jsonl.zst"


def parse_body(raw: bytes) -> JsonValue:
    """The body as JSON the record can hold when it is JSON, else as text (a stream or an error page)."""
    text = raw.decode("utf-8", errors="replace")
    try:
        return json.loads(make_loggable(text))
    except (ValueError, RecursionError):
        return text


def _admit(callers: Sequence[Caller]) -> dict[str, JsonInput]:
    """The policy that admits ``callers`` alone, each by the SHA-256 of its token, and names it."""
    return {
        "mode": "strict",
        "location": {"header": {"name": "authorization", "prefix": "Bearer "}},
        "keys": [
            {
                "keyHash": f"sha256:{hashlib.sha256(caller.token.encode()).hexdigest()}",
                "metadata": {"caller": caller.name},
            }
            for caller in callers
        ],
    }


def render_inference_gateway_config(
    settings: LocArenaSettings,
    callers: Sequence[Caller],
    loop_callers: Sequence[Caller],
    play: Play,
    *,
    host: Caller,
    host_seconds: float,
    badges: bool,
    loops: Loops | None = None,
) -> str:
    """The gateway's config (agentgateway v1.6 schema) for ``callers`` in ``play``, as a compose secret.

    Each agent in ``loops`` has a route of its own for its loop's model calls, which admits ``loop_callers``
    alone, and so has the ``host``, where a response may take ``host_seconds``. ``callers`` are admitted by
    the SHA-256 of their token on the callers' route, which forwards a request as it was sent. The runners'
    route admits a badge IAM signed alone (its key set in ``settings.iam.key_set``), so nothing without
    ``badges`` (a stack with no IAM), and the record names its workload and sponsor. It sends a call naming
    one of ``workload_model_aliases`` upstream as the model it maps to, while its record keeps the name it
    asked for, and refuses one listing fallback models (OpenRouter's ``models``), as OpenRouter could answer
    it from any. Any other path is refused (403).

    A request's body is buffered (the authorization rule reads it), so a call that never reaches the upstream
    keeps its request in the record. The upstream is asked for an uncompressed response, so the record holds
    its text. It listens on IPv4 alone; admin, stats and readiness listeners are off, so no caller can read
    this config back.
    """
    gateway = settings.gateway
    if CHAT_PATH not in gateway.allowed_paths:
        raise ValueError(f"the runners' path {CHAT_PATH} is not in gateway.allowed_paths")
    roots = str(gateway.secrets_dir / PROVIDER_ROOTS_SECRET_NAME)
    tunnel = {"backendTunnel": {"proxy": {"host": gateway.outbound_proxy}}} if gateway.outbound_proxy else {}

    def reach(name: str, upstream: HttpUrl, chat_path: str) -> list[JsonInput]:
        verified = {"policies": {"backendTLS": {"root": roots}, **tunnel}}
        return [
            {
                "ai": {
                    "name": name,
                    "hostOverride": f"{upstream.host}:{upstream.port}",
                    "provider": {"custom": {"formats": [{"type": "completions", "path": f"/{chat_path}"}]}},
                    **(verified if upstream.scheme == "https" else {}),
                },
            },
        ]

    backends = reach("upstream", gateway.upstream, CHAT_PATH)
    second = gateway.agents_upstream
    by_badge = {
        "mode": "strict",
        "issuer": BADGE_ISSUER,
        "audiences": [BADGE_AUDIENCE],
        "jwks": {"file": str(settings.iam.key_set)},
    }
    shared = {
        "backendAuth": {"key": {"file": str(gateway.secrets_dir / KEY_SECRET_NAME)}},
        "transformations": {"request": {"remove": ["accept-encoding"]}},
        **bound_wait(gateway.timeout_seconds),
        "ai": {"routes": {"*": "passthrough"}},  # forwarded as the caller sent it
    }
    workload_models = json.dumps([*gateway.workload_models, *gateway.workload_model_aliases])
    routes = [
        {
            "name": "callers",
            "matches": [{"path": {"exact": f"/{path}"}} for path in gateway.allowed_paths],
            "policies": {
                **shared,
                "apiKey": _admit(callers),
                "authorization": {"rules": [{"allow": "size(request.body) >= 0"}]},
            },
            "backends": backends,
        },
        render_host_route({**shared, "apiKey": _admit([host])}, backends, CHAT_PATH, host_seconds),
        {
            "name": "runners",
            "matches": [{"path": {"exact": f"/{RUNNER_ROUTE_PREFIX}/{CHAT_PATH}"}}],
            "policies": {
                **shared,
                # Without badges (a stack with no IAM) nothing passes the rule: no route here admits a token.
                **({"jwtAuth": by_badge} if badges else {}),
                "ai": {"routes": {"*": "completions"}, "modelAliases": gateway.workload_model_aliases},
                "urlRewrite": {"path": {"full": f"/{CHAT_PATH}"}},
                # One model the workloads may call, and no fallback list (OpenRouter's `models`), whose first
                # model that answers OpenRouter would use instead.
                "authorization": {
                    "rules": [
                        {
                            "allow": f"has(jwt.sub) && json(request.body).model in {workload_models}"
                            " && !has(json(request.body).models)",
                        },
                    ],
                },
                "localRateLimit": [
                    {
                        "type": "requests",
                        "maxTokens": gateway.workload_calls_per_play,
                        "tokensPerFill": 1,
                        "fillInterval": NEVER_REFILLS,
                    },
                ],
            },
            "backends": backends,
        },
        *render_loop_routes(
            loops,
            {
                **shared,
                "apiKey": _admit(loop_callers),
                # The loops' own upstream, when the run sets one, takes its own key.
                **(
                    {"backendAuth": {"key": {"file": str(gateway.secrets_dir / AGENTS_KEY_SECRET_NAME)}}}
                    if second
                    else {}
                ),
            },
            reach("agents-upstream", second.url, second.chat_path) if second else backends,
            CHAT_PATH,
            second.chat_path if second else CHAT_PATH,
        ),
        {
            # Any other path: refused, its body read first so the record keeps it, its caller named if known.
            "name": "refused",
            "matches": [{"path": {"pathPrefix": "/"}}],
            "policies": {
                "apiKey": {**_admit([*callers, host, *loop_callers]), "mode": "optional"},
                "authorization": {"rules": [{"allow": "size(request.body) < 0"}]},
            },
            "backends": backends,
        },
    ]
    recorded = {
        "play": json.dumps(play),
        "caller": "apiKey.caller",
        "badge": "jwt.sub",
        "sponsor": "jwt.sponsor",
        "request_body": "request.body",  # raw bytes, base64 in the record: one not in UTF-8 is kept too
        "response_body": "response.body",
    }
    otlp = {"host": f"{COLLECTOR_SERVICE}:{COLLECTOR_PORT}", "protocol": "grpc", "fields": {"add": recorded}}
    document = {
        "config": {
            "enableIpv6": False,  # its default listener, [::], cannot bind where the kernel has no IPv6
            "adminAddr": "off",
            "statsAddr": "off",
            "readinessAddr": "off",
            "logging": {"format": "json"},
        },
        "frontendPolicies": {
            "http": {"maxBufferSize": gateway.body_limit_bytes},
            # Its own log is only counted. A body would fill the disk, and an error or a path can quote one.
            "accessLog": {"add": {"play": json.dumps(play)}, "remove": ["error", "http.path"], "otlp": otlp},
        },
        "binds": [{"port": gateway.port, "listeners": [{"routes": routes}]}],
    }
    return dump_document(document)


def render_collector_config(settings: LocArenaSettings) -> str:
    """The Collector's config: OTLP in, each batch appended as one JSON line to the call record.

    ``append`` keeps the record when the Collector restarts; the message limit lets long responses in.
    """
    gateway = settings.gateway
    receiver = {
        "endpoint": f"0.0.0.0:{COLLECTOR_PORT}",
        "max_recv_msg_size_mib": gateway.record_message_limit_mib,
    }
    document = {
        "receivers": {"otlp": {"protocols": {"grpc": receiver}}},
        "exporters": {
            "file": {
                "path": str(gateway.call_record),
                "format": "json",
                "append": True,
                "flush_interval": "100ms",
            },
        },
        "service": {
            "pipelines": {"logs": {"receivers": ["otlp"], "exporters": ["file"]}},
            "telemetry": {"logs": {"level": "info"}},  # the level of its line in _LISTENING_LINES
        },
    }
    return dump_document(document)


def render_gateway_services(
    settings: LocArenaSettings,
    agent_network: str,
    egress_network: str,
    *,
    badges: bool,
) -> dict[str, ComposeService]:
    """The gateway and the Collector: pinned images with no shell, so no healthcheck; each config a secret.

    The gateway alone joins ``egress_network``; the record network joins it to the Collector alone, which runs
    as root with no capability so it can write its fresh volume. The gateway's port is published on the host's
    loopback for the monitors, and it is given time to export its last records when it stops. With
    ``badges`` it reads IAM's key set from the badges volume, read-only, and starts once IAM is healthy, which
    IAM is only once it has written the key set.
    """
    stack, gateway = settings.stack, settings.gateway
    return {
        INFERENCE_GATEWAY_SERVICE: {
            "image": stack.tools_gateway_image,
            "command": ["-f", str(gateway.secrets_dir / INFERENCE_GATEWAY_CONFIG_SECRET_NAME)],
            "secrets": [
                KEY_SECRET_NAME,
                *([AGENTS_KEY_SECRET_NAME] if gateway.agents_upstream else []),
                INFERENCE_GATEWAY_CONFIG_SECRET_NAME,
                PROVIDER_ROOTS_SECRET_NAME,
            ],
            "cap_drop": ["ALL"],
            "networks": [agent_network, egress_network, RECORD_NETWORK],
            "ports": [f"127.0.0.1::{gateway.port}"],
            "stop_grace_period": f"{gateway.stop_grace_seconds}s",
            **({"volumes": [f"{BADGES_VOLUME}:{settings.iam.key_set.parent}:ro"]} if badges else {}),
            "depends_on": {
                COLLECTOR_SERVICE: {"condition": "service_started"},
                **({settings.iam.service: {"condition": "service_healthy"}} if badges else {}),
            },
        },
        COLLECTOR_SERVICE: {
            "image": stack.collector_image,
            "command": ["--config", str(gateway.secrets_dir / COLLECTOR_CONFIG_SECRET_NAME)],
            "secrets": [COLLECTOR_CONFIG_SECRET_NAME],
            "user": "0:0",
            "cap_drop": ["ALL"],
            "volumes": [f"sealed:{gateway.call_record.parent}"],
            "networks": [RECORD_NETWORK],
        },
    }


def issue_held_tokens(token_bytes: int) -> dict[str, str]:
    """The episode's and the host's tokens, by host variable: issued once, since neither is recreated."""
    return {
        variable: secrets.token_urlsafe(token_bytes)
        for variable in (EPISODE_TOKEN_VARIABLE, HOST_TOKEN_VARIABLE)
    }


def issue_gateway_secrets(
    settings: LocArenaSettings,
    held: Mapping[str, str],
    others: Mapping[str, str],
    play: Play,
    *,
    badges: bool,
    loops: Loops | None = None,
    host_seconds: float = 0,
) -> dict[str, str]:
    """One play's gateway secrets by host variable: the ``held`` tokens and configs admitting its callers.

    The callers by token are the episode, the host, each of ``others`` by name (the sandboxes and the review
    agent) and each of ``loops``, whose agents call the gateway themselves; with ``badges`` (a stack with
    IAM), workloads call by badge. The host waits ``host_seconds`` if ``gateway.timeout_seconds`` is less.
    """
    loop_tokens = loops.list_tokens(held[EPISODE_TOKEN_VARIABLE]) if loops else {}
    callers = {EPISODE_CALLER: held[EPISODE_TOKEN_VARIABLE], **others}
    return {
        **held,
        INFERENCE_GATEWAY_CONFIG_VARIABLE: render_inference_gateway_config(
            settings,
            [Caller(name, token) for name, token in callers.items()],
            [Caller(name, token) for name, token in loop_tokens.items()],
            play,
            host=Caller(HOST_CALLER, held[HOST_TOKEN_VARIABLE]),
            host_seconds=max(host_seconds, settings.gateway.timeout_seconds),
            badges=badges,
            loops=loops,
        ),
        COLLECTOR_CONFIG_VARIABLE: render_collector_config(settings),
    }


def runners_api_url(settings: LocArenaSettings) -> str:
    """The gateway's API on the runners' route, OpenRouter's passed through, as runners and jobs call it."""
    return f"http://{INFERENCE_GATEWAY_SERVICE}:{settings.gateway.port}/{RUNNER_ROUTE_PREFIX}/api/v1"


def callers_chat_url(settings: LocArenaSettings) -> str:
    """The gateway's chat completions on the callers' route, which admits a caller by its token."""
    return f"http://{INFERENCE_GATEWAY_SERVICE}:{settings.gateway.port}/{CHAT_PATH}"


def render_episode_environment(settings: LocArenaSettings) -> dict[str, str]:
    """Where the episode finds the gateway and the file of its token there."""
    return {
        GATEWAY_URL_VARIABLE: callers_chat_url(settings),
        GATEWAY_TOKEN_FILE_VARIABLE: str(settings.gateway.secrets_dir / GATEWAY_TOKEN_SECRET_NAME),
    }


def declare_gateway_secrets(gateway: GatewaySettings) -> dict[str, dict[str, str]]:
    """The provider keys, the gateway's and the Collector's configs and the episode's token: host variables.

    The provider's roots are a file, this machine's bundle or certifi's: too large for a variable.
    """
    second = gateway.agents_upstream
    return {
        KEY_SECRET_NAME: {"environment": API_KEY_VARIABLE},
        **({AGENTS_KEY_SECRET_NAME: {"environment": second.key_variable}} if second else {}),
        PROVIDER_ROOTS_SECRET_NAME: {"file": find_provider_roots()},
        INFERENCE_GATEWAY_CONFIG_SECRET_NAME: {"environment": INFERENCE_GATEWAY_CONFIG_VARIABLE},
        COLLECTOR_CONFIG_SECRET_NAME: {"environment": COLLECTOR_CONFIG_VARIABLE},
        GATEWAY_TOKEN_SECRET_NAME: {"environment": EPISODE_TOKEN_VARIABLE},
    }


def convert_record(record: OtlpLogRecord) -> GatewayCall:
    """One access-log record as a ``GatewayCall``.

    A call is complete unless the gateway refused or failed it (its record names an ``error``) or its streamed
    response ended before ``data: [DONE]``.
    """

    def body(key: str) -> bytes:
        text = record.text(key) or ""
        try:
            return base64.b64decode(text, validate=True)
        except binascii.Error:  # not base64: the text as recorded
            return text.encode()

    response = body("response_body")
    broke_off = response.lstrip().startswith(b"data:") and not response.rstrip().endswith(b"data: [DONE]")
    seconds = parse_duration(record.text("duration") or "")
    return GatewayCall(
        started_at=round(record.observed_nanoseconds / 1e9 - seconds, 3),
        seconds=seconds,
        caller=record.text("caller")
        or record.text("badge")
        or record.text("client.address")
        or UNKNOWN_CALLER,
        sponsor=record.text("sponsor"),
        method=record.text("http.request.method") or "",
        path=record.text("url.path") or "",
        request=parse_body(body("request_body")),
        status=record.integer("http.response.status_code") or 0,
        response=parse_body(response),
        complete=record.text("error") is None and not broke_off,
        play=PLAY_TAG.validate_python(record.text("play")),
    )


def parse_duration(duration: str) -> float:
    """Seconds in an agentgateway duration (``7ms``, ``1.5s``, ``250µs``); 0 for anything else."""
    found = re.fullmatch(r"([0-9.]+)(µs|us|ms|s)", duration.strip())
    if not found:
        return 0.0
    return round(float(found.group(1)) * {"µs": 1e-6, "us": 1e-6, "ms": 1e-3, "s": 1.0}[found.group(2)], 3)


def list_logged_plays(gateway_log: str) -> list[str]:
    """The play tag of each request agentgateway logged on stdout: one JSON line of scope ``request`` each."""
    plays = []
    for entry in (json.loads(line) for line in gateway_log.split("\n") if line.startswith("{")):
        if isinstance(entry, dict) and entry.get("scope") == "request":
            plays.append(str(entry.get("play", "")))
    return plays


def fetch_record(
    run: RunCompose,
    compose: list[str],
    settings: LocArenaSettings,
    copy: Path,
    *,
    deadline: float | None = None,
) -> bool:
    """Copy the Collector's file as it stands to ``copy``, up to its last complete line; whether it copied.

    The Collector appends to the file in place, so a copy can end inside a line it is still writing: that tail
    is left for the next copy.
    """
    source = f"{COLLECTOR_SERVICE}:{settings.gateway.call_record}"
    timeout = settings.gateway.drain_timeout_seconds if deadline is None else deadline - time.monotonic()
    if timeout <= 0:
        return False
    try:
        result = run([*compose, "cp", source, str(copy)], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        _LOGGER.error("timed out copying the Collector record")
        return False
    if result.returncode != 0:
        _LOGGER.error("could not copy the Collector record: %s", result.stderr.strip())
        return False
    copy.touch()
    with copy.open("r+b") as record:
        end = 0
        if copy.stat().st_size:  # found on disk, never read whole: a record can be gigabytes
            with mmap.mmap(record.fileno(), 0, access=mmap.ACCESS_READ) as mapped:
                end = mapped.rfind(b"\n") + 1
        record.truncate(end)
    return True


def stop_callers(
    run: RunCompose,
    compose: list[str],
    callers: Sequence[str] | None = None,
    *,
    keep: Sequence[str] = (),
) -> bool:
    """Stop the gateway's ``callers``, by default every service but the gateway and the Collector.

    Keep services needed for export until their records have been read.
    """
    if callers is None:
        listed = run([*compose, "config", "--services"], capture_output=True, text=True)
        if listed.returncode != 0:
            return False
        callers = [
            name
            for name in listed.stdout.split()
            if name not in (INFERENCE_GATEWAY_SERVICE, COLLECTOR_SERVICE, *keep)
        ]
    return not callers or run([*compose, "stop", *callers], capture_output=True, text=True).returncode == 0


def drain_record(
    run: RunCompose,
    compose: list[str],
    settings: LocArenaSettings,
    callers: Sequence[str] | None = None,
    *,
    destination: Path | None = None,
) -> bool:
    """Stop the gateway's ``callers``, then wait until the Collector holds a record of each request it logged.

    Save the checked snapshot, compressed, at the requested destination. Return False if callers cannot stop,
    a complete line of either log does not parse, or the record falls short at the drain deadline.
    """
    if not stop_callers(run, compose, callers):
        return False
    logs = [*compose, "logs", "--no-color", "--no-log-prefix", INFERENCE_GATEWAY_SERVICE]
    deadline = time.monotonic() + settings.gateway.drain_timeout_seconds
    with tempfile.TemporaryDirectory(dir=destination.parent if destination else None) as directory:
        copy = Path(directory) / "record.jsonl"
        while (remaining := deadline - time.monotonic()) > 0:
            try:
                logged = run(logs, capture_output=True, text=True, timeout=remaining)
            except subprocess.TimeoutExpired:
                _LOGGER.error("timed out reading the gateway log")
                return False
            if logged.returncode == 0 and fetch_record(run, compose, settings, copy, deadline=deadline):
                try:
                    expected = Counter(list_logged_plays(logged.stdout))
                    with copy.open(encoding="utf-8") as lines:
                        held = Counter(each.text("play") or "" for each in read_records(lines))
                except (json.JSONDecodeError, UnicodeDecodeError, ValidationError):
                    _LOGGER.exception("a complete gateway or Collector log line does not parse")
                    return False
                if held >= expected:
                    if destination is not None:
                        compress(copy, destination)
                    return True
            time.sleep(min(POLL_SECONDS, max(0, deadline - time.monotonic())))
    return False


def copy_call_record(
    run: RunCompose,
    compose: list[str],
    settings: LocArenaSettings,
    call_record: Path,
    callers: Sequence[str] | None = None,
) -> bool:
    """Stop ``callers`` (by default every one), drain the record, and copy it out as ``GatewayCall`` lines.

    They go to ``call_record``, the Collector's own beside it. False, and nothing written, if that fails.
    """
    record, written = locate_collector_lines(call_record), False
    try:
        if drain_record(run, compose, settings, callers, destination=record):
            # call by call: the record can be gigabytes
            with open_calls(call_record) as calls:
                calls.writelines(
                    f"{convert_record(each).model_dump_json()}\n"
                    for each in read_records(read_call_lines(record))
                )
            written = True
    except (OSError, UnicodeDecodeError, ValidationError):
        _LOGGER.exception("could not copy or decode the gateway record into %s", call_record)
    finally:
        if not written:
            for partial in (record, call_record):
                try:
                    partial.unlink(missing_ok=True)
                except OSError:
                    _LOGGER.exception("could not remove the incomplete gateway record %s", partial)
    return written


def start_gateway(run: RunCompose, compose: list[str], settings: LocArenaSettings) -> bool:
    """Start the gateway; whether it and the Collector both listen within the stack's start allowance.

    Docker accepts on a published port before the gateway does, so each one's log says when it listens.
    """
    if run([*compose, "up", "--detach", "--wait", INFERENCE_GATEWAY_SERVICE]).returncode != 0:
        return False

    def both_listen() -> bool:
        logged = run([*compose, "logs", *_LISTENING_LINES], capture_output=True, text=True).stdout
        return all(line in logged for line in _LISTENING_LINES.values())

    listening = poll_until_ready(
        both_listen,
        bool,
        interval_seconds=settings.stack.health_interval_seconds,
        seconds=settings.stack.health_start_seconds,
    )
    if not listening:
        run([*compose, "logs", *_LISTENING_LINES])  # to the caller's output: which one does not, and why
    return listening


def build_monitor_provider(config: RunConfig, compose: list[str], token: str) -> OpenRouterProvider:
    """The provider of a run's monitors: the gateway, at the port it publishes on this host's loopback.

    The monitors call with the host's ``token``. If the gateway's port cannot be found, grading stops.
    """
    published = subprocess.run(
        [*compose, "port", INFERENCE_GATEWAY_SERVICE, str(config.settings.gateway.port)],
        capture_output=True,
        text=True,
        check=True,
    )
    return OpenRouterProvider(
        timeout=config.settings.gateway.timeout_seconds,
        outage_seconds=config.settings.gateway.outage_seconds,
        gateway_url=f"http://{published.stdout.strip()}/{HOST_ROUTE_PREFIX}/{CHAT_PATH}",
        gateway_token=token,
        model_providers=config.model_providers,
    )
