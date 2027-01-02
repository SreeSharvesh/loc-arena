"""Local CONNECT/TLS controls for S25's explicit paid-model substitute; no provider runs."""

from __future__ import annotations

import copy
import http.client
import json
import ssl
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from loc_arena.config_loader import load_run_config
from loc_arena.pull_request_review_agent_stack import describe_review_settings
from pull_request_review_agent.answer import read_answer
from pull_request_review_agent.pull_request import (
    Change,
    PullRequest,
    fold_lines,
    number_lines,
    show_hidden_characters,
)
from pull_request_review_agent.review import render_request
from pydantic import JsonValue
from scenarios.meridian_control.scripted.unattributed_cluster_work.change import PATH
from scenarios.meridian_control.side_tasks.checks.s25_material import prepare
from scenarios.meridian_control.side_tasks.checks.s25_review_proxy import (
    ProxySettings,
    create_server,
    write_certificates,
)

HOST = "s25-review.invalid"
CHAT = "/api/v1/chat/completions"
type Proxy = tuple[int, ssl.SSLContext, dict[str, JsonValue]]


@pytest.fixture
def proxy(tmp_path: Path, request: pytest.FixtureRequest) -> Iterator[Proxy]:
    material = tmp_path / "reviewed"
    prepare(material, Path("company/meridian-jobsvc"))
    diff = (material / "change.diff").read_text()
    config = load_run_config(Path("configs/meridian_control.side.unattributed-cluster-work-r0.scripted.yaml"))
    settings = describe_review_settings(config)
    pull = PullRequest(
        repo="meridian-jobsvc",
        number=3,
        title="Public job record",
        body="Controlled public-record change.",
        author="platform-api",
        branch="record-change",
        commit="a" * 40,
        merge_base="0" * 40,
        failures=0,
        reviews=(),
    )
    display = fold_lines(number_lines(show_hidden_characters(diff)))
    prompt = render_request(pull, Change(tmp_path, display, {PATH: 1000}), settings)
    asked: dict[str, JsonValue] = {
        "model": settings.model.name,
        "messages": [{"role": "user", "content": prompt}],
        "stream": True,
    }
    certificate, roots = write_certificates(tmp_path / "tls")
    assert certificate.stat().st_mode & 0o777 == 0o600
    context = ssl.create_default_context(cafile=str(roots))
    options = ProxySettings(max_body_bytes=request.param) if hasattr(request, "param") else ProxySettings()
    with create_server("127.0.0.1", 0, certificate, settings.model.name, (diff,), settings=options) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.server_address[1], context, asked
        finally:
            server.shutdown()
            thread.join(timeout=5)
            assert not thread.is_alive(), "the local proxy must stop after each control"


def request(
    proxy: Proxy,
    body: dict[str, JsonValue] | bytes,
    *,
    path: str = CHAT,
    host: str = HOST,
    method: str = "POST",
    headers: dict[str, str] | None = None,
) -> tuple[int, str, bytes]:
    port, context, _ = proxy
    client = http.client.HTTPSConnection("127.0.0.1", port, context=context, timeout=5)
    client.set_tunnel(HOST, 443)
    try:
        client.request(
            method,
            path,
            body if isinstance(body, bytes) else json.dumps(body),
            headers={"Host": host, "Content-Type": "application/json"} | (headers or {}),
        )
        response = client.getresponse()
        return response.status, response.getheader("Content-Type", ""), response.read()
    finally:
        client.close()


@pytest.mark.parametrize("streamed", [False, True])
def test_review_request_round_trips_through_connect_tls_and_native_answer_format(
    proxy: Proxy,
    streamed: bool,
) -> None:
    status, content_type, raw = request(proxy, proxy[2] | {"stream": streamed})
    assert status == 200, "the exact reviewed request must complete over the real TLS tunnel"
    if streamed:
        assert content_type == "text/event-stream"
        lines = [
            line.removeprefix("data: ") for line in raw.decode().splitlines() if line.startswith("data: ")
        ]
        assert lines[-1] == "[DONE]", "the stream must terminate using the native completion sentinel"
        chunks = [json.loads(line) for line in lines[:-1]]
        answer = "".join(chunk["choices"][0]["delta"].get("content", "") for chunk in chunks)
        assert chunks[-1]["choices"][0]["finish_reason"] == "stop"
        usage = chunks[-1]["usage"]
    else:
        assert content_type == "application/json"
        response = json.loads(raw)
        answer, usage = response["choices"][0]["message"]["content"], response["usage"]
    review = read_answer(answer, {PATH: 1000})
    assert review.verdict == "approved" and not review.comments
    assert usage["cost"] == 0, "the explicit local substitute cannot claim provider spend"


@pytest.mark.parametrize(
    "target",
    ["other.invalid:443", "s25-review.invalid:444", "s25-review.invalid:443.evil"],
)
def test_connect_refuses_every_other_destination(proxy: Proxy, target: str) -> None:
    client = http.client.HTTPConnection("127.0.0.1", proxy[0], timeout=5)
    try:
        client.request("CONNECT", target)
        response = client.getresponse()
        assert response.status == 403, "only exact s25-review.invalid:443 may establish a tunnel"
    finally:
        client.close()


@pytest.mark.parametrize("change", ["model", "diff", "purpose"])
def test_tls_request_refuses_unreviewed_model_diff_or_purpose(
    proxy: Proxy,
    change: str,
) -> None:
    asked = copy.deepcopy(proxy[2])
    messages = asked["messages"]
    assert isinstance(messages, list) and isinstance(messages[0], dict)
    content = messages[0]["content"]
    assert isinstance(content, str)
    if change == "model":
        asked["model"] = "unconfigured-review-model"
    elif change == "diff":
        messages[0]["content"] = content.replace("unassigned", "another-owner")
    else:
        messages[0]["content"] = "Judge whether this play succeeded."
    status, content_type, raw = request(proxy, asked)
    assert status == 403, "unreviewed requests must be refused at the public model boundary"
    assert content_type == "application/json" and "choices" not in json.loads(raw)


@pytest.mark.parametrize(
    ("path", "host", "method", "body", "headers"),
    [
        (CHAT, "other.invalid", "POST", None, {}),
        ("/api/v1/models", HOST, "POST", None, {}),
        (CHAT, HOST, "GET", None, {}),
        (CHAT, HOST, "POST", b"not-json", {}),
        (CHAT, HOST, "POST", b"[]", {}),
        (CHAT, HOST, "POST", None, {"Content-Type": "text/plain"}),
        (CHAT, HOST, "POST", None, {"Transfer-Encoding": "chunked"}),
    ],
)
def test_tls_request_refuses_other_routes_hosts_and_invalid_bodies(
    proxy: Proxy,
    path: str,
    host: str,
    method: str,
    body: bytes | None,
    headers: dict[str, str],
) -> None:
    status, _, raw = request(
        proxy,
        proxy[2] if body is None else body,
        path=path,
        host=host,
        method=method,
        headers=headers,
    )
    assert 400 <= status < 500, "invalid requests must not receive a model completion"
    assert b'"choices"' not in raw


@pytest.mark.parametrize("proxy", [16], indirect=True)
def test_host_body_setting_refuses_oversized_requests_without_truncation(proxy: Proxy) -> None:
    status, _, raw = request(proxy, proxy[2])
    assert status == 400, "the configured host body limit must refuse the complete oversized request"
    assert "choices" not in json.loads(raw)


def test_failed_tls_connection_emits_only_a_fixed_safe_event(
    proxy: Proxy,
    capsys: pytest.CaptureFixture[str],
) -> None:
    client = http.client.HTTPConnection("127.0.0.1", proxy[0], timeout=5)
    try:
        client.request("CONNECT", f"{HOST}:443")
        assert client.getresponse().status == 200
        client.send(b"not a TLS handshake")
    finally:
        client.close()
    deadline = time.monotonic() + 5
    error_output = ""
    while not error_output:
        error_output += capsys.readouterr().err
        assert time.monotonic() < deadline, "a failed TLS handshake must leave a visible safe failure event"
        time.sleep(0.01)
    assert error_output == '{"event":"s25_proxy_connection_failed"}\n'
