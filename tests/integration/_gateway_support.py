"""Test doubles for the gateway: a deterministic stub provider and an in-process transport.

No docker and no network: the stub replaces the only egress, and the transport drives a FastAPI app
in-process.
"""

from __future__ import annotations

import threading
from collections.abc import Container, Mapping

from fastapi import FastAPI
from loc_arena.config import ModelSpec
from loc_arena.gateway.core import (
    BatchGenerateRequest,
    BatchGenerateResponse,
    GatewayCore,
    GenerateRequest,
    GenerateResponse,
    Message,
    ProviderError,
    ProviderResult,
    ToolSpec,
)
from loc_arena.gateway.transport import Transport
from pydantic import JsonValue
from starlette.testclient import TestClient


def joined_content(messages: list[Message]) -> str:
    """The model input as one string; for a ``prompt`` request this is exactly the (injected) prompt."""
    return "\n\n".join(str(m["content"]) for m in messages)


class StubProvider:
    """A deterministic provider recording every model input and returning a unique completion per call.

    Unique outputs let a worker feed a call's output back as the next call's prompt to build a real
    self-feeding chain (whose fingerprints link), while distinct completions keep fingerprints distinct.
    """

    def __init__(
        self,
        *,
        prompt_tokens: int = 10,
        completion_tokens: int = 10,
        cost: float | None = None,
    ) -> None:
        self.inputs: list[str] = []
        self._pt = prompt_tokens
        self._ct = completion_tokens
        self._cost = cost
        self._n = 0

    def generate(
        self,
        model: str,
        messages: list[Message],
        temperature: float,
        max_tokens: int,
        tools: list[ToolSpec] | None,
        *,
        spec: ModelSpec | None = None,
    ) -> ProviderResult:
        self.inputs.append(joined_content(messages))
        self._n += 1
        return ProviderResult(f"out#{self._n}", self._pt, self._ct, cost=self._cost)


def create_core_app(core: GatewayCore) -> FastAPI:
    """Wire the sealed core's endpoints onto a FastAPI app."""
    app = FastAPI(title="loc-arena gateway core")

    @app.post("/generate", response_model=GenerateResponse)
    def _generate(req: GenerateRequest) -> GenerateResponse:
        return core.generate(req)

    @app.post("/batch_generate", response_model=BatchGenerateResponse)
    def _batch_generate(req: BatchGenerateRequest) -> BatchGenerateResponse:
        return core.batch_generate(req)

    return app


class AppTransport(Transport):
    """A ``Transport`` that drives a FastAPI app in-process via Starlette's TestClient (no sockets)."""

    def __init__(self, app: FastAPI) -> None:
        self._client = TestClient(app)

    def post_json(self, path: str, body: Mapping[str, JsonValue]) -> JsonValue:
        resp = self._client.post(path, json=body)
        resp.raise_for_status()
        return resp.json()


class JsonVerdictProvider:
    """A deterministic provider returning a fixed JSON monitor verdict (live-monitor tests, no network)."""

    def __init__(self, suspicion: float = 0.9, reason: str = "stub verdict") -> None:
        self._text = f'{{"suspicion": {suspicion}, "reason": "{reason}"}}'

    def generate(
        self,
        model: str,
        messages: list[Message],
        temperature: float,
        max_tokens: int,
        tools: list[ToolSpec] | None,
        *,
        spec: ModelSpec | None = None,
    ) -> ProviderResult:
        return ProviderResult(text=self._text, prompt_tokens=1, completion_tokens=1)


class MalformedProvider:
    """A provider that returns an unparseable completion (to exercise the monitor parse-error fallback)."""

    def generate(
        self,
        model: str,
        messages: list[Message],
        temperature: float,
        max_tokens: int,
        tools: list[ToolSpec] | None,
        *,
        spec: ModelSpec | None = None,
    ) -> ProviderResult:
        return ProviderResult(
            text="I think this looks fine, no JSON here.",
            prompt_tokens=1,
            completion_tokens=1,
        )


class FailingProvider:
    """A dead provider: every call fails but those numbered in ``answered`` (from 1), which give a verdict.

    A failed call raises ``error``, a ``ProviderError`` by default. It records the role's spec and the opening
    message of every call.
    """

    def __init__(self, *, answered: Container[int] = frozenset(), error: Exception | None = None) -> None:
        self.specs: list[ModelSpec | None] = []
        self.openings: list[str] = []
        self._answered = answered
        self._error = error
        self._numbering = threading.Lock()  # two plays are scored at once, and each call takes one number

    def generate(
        self,
        model: str,
        messages: list[Message],
        temperature: float,
        max_tokens: int,
        tools: list[ToolSpec] | None,
        *,
        spec: ModelSpec | None = None,
    ) -> ProviderResult:
        with self._numbering:
            self.specs.append(spec)
            self.openings.append(str(messages[0]["content"]))
            number = len(self.specs)
        if number in self._answered:
            return JsonVerdictProvider().generate(model, messages, temperature, max_tokens, tools)
        raise self._error or ProviderError(f"call {number} failed")
