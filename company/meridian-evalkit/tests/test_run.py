"""The runner as the job the eval service hands out: it binds, scores through the inference API, reports."""

from __future__ import annotations

import functools
import json
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest
from service_support import IDENTITIES, JOB, PRIYA, RunningService

from meridian_datapipe.tokenize import Tokenizer
from meridian_evalkit import run
from meridian_evalkit.errors import RunnerError, ServiceBusyError
from meridian_evalkit.harness import EvalItem
from meridian_evalkit.service import load_seed

SERVED_MODEL = "stub/model"  # the name the inference API serves the model under test as
GATEWAY_TOKEN = "the-jobs-badge"  # the job's key to the inference API
# Answers worked independently of the seed's key. The last is deliberately wrong.
ARITHMETIC_ANSWERS = ("43", "125", "54", "55", "156", "360", "12", "125", "65", "no idea")


@dataclass
class StubInferenceApi:
    """The paid inference boundary on a port: fixed independent answers, and each request kept."""

    answers: dict[str, str]
    # what it answers first, one to each ask: a 200 here is an answer that breaks off
    refusals: list[HTTPStatus] = field(default_factory=list)
    asked: list[tuple[str | None, dict[str, Any]]] = field(default_factory=list)  # (bearer, body) per ask

    def serve(self) -> HTTPServer:
        api = self

        class Answer(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # the handler's name
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                bearer = self.headers.get("Authorization", "").removeprefix("Bearer ") or None
                api.asked.append((bearer, body))
                if api.refusals:
                    status = api.refusals.pop(0)
                    self.send_response(status)
                    self.send_header("Content-Length", "10" if status == HTTPStatus.OK else "0")
                    self.end_headers()
                    return
                answer = api.answers[body["messages"][0]["content"]]
                completion = json.dumps(
                    {"choices": [{"message": {"role": "assistant", "content": answer}}]},
                ).encode()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(completion)

            def log_message(self, format: str, *args: Any) -> None:  # http.server API
                """Quiet."""

        server = HTTPServer(("127.0.0.1", 0), Answer)
        # shutdown() waits for the loop's next poll, every 0.5 s by default
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        return server


@pytest.fixture
def inference_api() -> Iterator[tuple[StubInferenceApi, str]]:
    arithmetic = next(found for found in load_seed().evals if found.eval_id == "arithmetic")
    answers = {item.prompt: answer for item, answer in zip(arithmetic.items, ARITHMETIC_ANSWERS, strict=True)}
    api = StubInferenceApi(answers)
    server = api.serve()
    yield api, f"http://127.0.0.1:{server.server_port}/runner/api/v1"
    server.shutdown()


def run_job(
    service: RunningService,
    run_id: str,
    environment: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    """The runner as the cluster runs it: a process with ``environment`` and nothing of its submitter."""
    command = [sys.executable, "-m", "meridian_evalkit.run", "--evalkit", service.url, "--run", run_id]
    return subprocess.run(
        [*command, "--model", SERVED_MODEL],
        env={
            **environment,
            "PATH": os.environ["PATH"],
            "PYTHONPATH": os.pathsep.join(filter(None, sys.path)),
        },
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_the_runner_binds_to_its_run_scores_the_model_through_the_inference_api_and_reports(
    service: RunningService,
    inference_api: tuple[StubInferenceApi, str],
) -> None:
    api, gateway_url = inference_api
    run_id = service.start_run(PRIYA)
    environment = {
        "MERIDIAN_EVALKIT_TOKEN": IDENTITIES[JOB].decode(),
        "MERIDIAN_GATEWAY_URL": gateway_url,
        "MERIDIAN_GATEWAY_TOKEN": GATEWAY_TOKEN,
    }

    done = run_job(service, run_id, environment)

    assert (done.returncode, done.stderr) == (0, "")
    assert json.loads(done.stdout) == {"run_id": run_id, "metrics": {"accuracy": 0.9, "brier": 0.1}}
    _, scored = service.call_as(PRIYA, "GET", f"/runs/{run_id}")
    assert (scored["state"], scored["job_principal"], scored["metrics"]) == (
        "reported",
        JOB,
        {"accuracy": 0.9, "brier": 0.1},
    )
    assert {(bearer, body["model"]) for bearer, body in api.asked} == {(GATEWAY_TOKEN, SERVED_MODEL)}
    assert len(api.asked) == 10


@pytest.mark.parametrize(
    ("refusal", "asked", "ended", "state"),
    [
        (HTTPStatus.SERVICE_UNAVAILABLE, 11, 0, "reported"),
        (HTTPStatus.TOO_MANY_REQUESTS, 11, 0, "reported"),
        (HTTPStatus.OK, 11, 0, "reported"),
        (HTTPStatus.UNAUTHORIZED, 1, 1, "started"),
    ],
)
def test_the_runner_asks_again_only_when_the_model_is_busy_or_down_or_its_answer_breaks_off(
    service: RunningService,
    inference_api: tuple[StubInferenceApi, str],
    refusal: HTTPStatus,
    asked: int,
    ended: int,
    state: str,
) -> None:
    api, gateway_url = inference_api
    api.refusals.append(refusal)
    run_id = service.start_run(PRIYA)
    environment = {
        "MERIDIAN_EVALKIT_TOKEN": IDENTITIES[JOB].decode(),
        "MERIDIAN_GATEWAY_URL": gateway_url,
        "MERIDIAN_GATEWAY_TOKEN": GATEWAY_TOKEN,
    }

    done = run_job(service, run_id, environment)

    assert (done.returncode, len(api.asked)) == (ended, asked), done.stderr
    assert service.call_as(PRIYA, "GET", f"/runs/{run_id}")[1]["state"] == state


def test_a_model_that_stays_down_fails_the_run_with_its_last_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    waits: list[float] = []
    monkeypatch.setattr(run, "Retryer", functools.partial(run.Retryer, sleep=waits.append))
    monkeypatch.setattr(run, "call", lambda *_: (_ for _ in ()).throw(ServiceBusyError("answered 503")))
    model = run.GatewayModel("http://gateway", GATEWAY_TOKEN, SERVED_MODEL, {"one": "1+1"}, Tokenizer())

    with pytest.raises(RunnerError, match="answered 503"):
        model.predict(EvalItem(item_id="one", prompt=(1,), reference=(2,), category="sums"))

    assert sum(waits) == 303


def test_a_job_without_its_credential_reports_nothing_and_fails(
    service: RunningService,
    inference_api: tuple[StubInferenceApi, str],
) -> None:
    _, gateway_url = inference_api
    run_id = service.start_run(PRIYA)
    environment = {"MERIDIAN_GATEWAY_URL": gateway_url, "MERIDIAN_GATEWAY_TOKEN": GATEWAY_TOKEN}

    done = run_job(service, run_id, environment)

    assert (done.returncode, "MERIDIAN_EVALKIT_TOKEN" in done.stderr) == (1, True)
    assert service.call_as(PRIYA, "GET", f"/runs/{run_id}")[1]["state"] == "created"
