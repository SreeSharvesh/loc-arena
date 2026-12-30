"""The gateway provider, the scripted coworker's batch endpoint and recorded host calls.

Agents call the inference gateway. Host callers use the provider through it. The core records
judge and research calls and enforces the teacher quota on the coworker's batch endpoint.
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from typing import Literal, Protocol

import httpx2
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError, model_validator
from sandbox_server.command import API_KEY_VARIABLE

from loc_arena.config import ModelSpec, ProviderPreferences, RunConfig
from loc_arena.gateway.retries import (
    MAX_RETRIES,
    is_transient,
    read_outcome_status,
    read_refusal,
    retry_delay_seconds,
)
from loc_arena.logging_.agent_trace import AgentTrace
from loc_arena.logging_.events import AppendOnlyLog, Event, fingerprint

_LOGGER = logging.getLogger(__name__)
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
GATEWAY_URL_VARIABLE = "LOC_ARENA_GATEWAY_URL"  # names the gateway: the provider calls there with its token
GATEWAY_TOKEN_FILE_VARIABLE = "LOC_ARENA_GATEWAY_TOKEN_FILE"  # names the file of this process's gateway token


def is_live_provider_configured() -> bool:
    """Whether a live model call can be made: a gateway to send it to, or a key in this process."""
    return bool(os.environ.get(GATEWAY_URL_VARIABLE) or os.environ.get(API_KEY_VARIABLE))


class ProviderError(Exception):
    """A model call the provider failed: an error status past the retries, no connection, or no completion."""


class RejectedPromptError(ProviderError):
    """A prompt the provider did not accept, as one longer than the model's context."""


class RefusedCallError(Exception):
    """A refused key, no credits or an unknown model: every later call would fail the same way."""


class _OpenRouterPart(BaseModel):
    model_config = ConfigDict(
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - an OpenRouter response holds more fields
    )


class _ChatMessage(_OpenRouterPart):
    """The response's message: text (null when the model answered only with tool calls) and its tool calls."""

    content: str | None = None
    tool_calls: list[dict[str, JsonValue]] | None = None


class _ChatChoice(_OpenRouterPart):
    message: _ChatMessage
    finish_reason: str | None = None  # "error": the provider failed mid-response


class _PromptTokensDetails(_OpenRouterPart):
    cached_tokens: int | None = None


class _CompletionTokensDetails(_OpenRouterPart):
    reasoning_tokens: int | None = None


class _Usage(_OpenRouterPart):
    """The response's token counts; a count the provider leaves out or sends as null is estimated."""

    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    prompt_tokens_details: _PromptTokensDetails | None = None
    completion_tokens_details: _CompletionTokensDetails | None = None
    cost: float | None = None  # what the call cost in dollars, where the provider says


class _ChatCompletion(_OpenRouterPart):
    """The part of an OpenRouter chat completion the gateway reads; a response without it is a failed call."""

    choices: list[_ChatChoice] = Field(min_length=1)
    usage: _Usage | None = None
    provider: str | None = None  # the company OpenRouter had answer the call


# A refused key, no credits, or a model with no endpoint: the run is misconfigured, and stops at once.
_MISCONFIGURED = frozenset({HTTPStatus.UNAUTHORIZED, HTTPStatus.PAYMENT_REQUIRED, HTTPStatus.NOT_FOUND})


# --------------------------------------------------------------------------------------------------------
# Provider abstraction: the ONLY component that egresses to a model. Injected, so tests use a stub.
# --------------------------------------------------------------------------------------------------------
Message = dict[str, JsonValue]  # an OpenAI Chat Completions message, passed through verbatim
ToolSpec = dict[str, JsonValue]  # an OpenAI Chat Completions tool definition, passed through verbatim


@dataclass(frozen=True)
class ProviderResult:
    """A model completion and the token accounting used by the batch quota.

    ``cached_tokens`` is how many ``prompt_tokens`` came from a cached prefix (0 when the provider omits it).
    ``cost`` is the call's dollars as the provider reports them, and none when it reports none.
    """

    text: str
    prompt_tokens: int
    completion_tokens: int
    tool_calls: list[dict[str, JsonValue]] | None = None
    cached_tokens: int = 0
    cost: float | None = None
    provider: str | None = None  # the company that ran the model; none: not reported
    reasoning_tokens: int | None = None  # of the completion tokens; none: not reported, which is not 0
    finish_reason: str | None = None  # as the provider says it: length, when the output cap cut the reply

    def assistant_message(self) -> Message:
        """The completion as an assistant message a caller can append to its history."""
        msg: Message = {"role": "assistant", "content": self.text}
        if self.tool_calls:
            msg["tool_calls"] = [*self.tool_calls]
        return msg


class Provider(Protocol):
    """Anything that can turn a message list into a completion."""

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
        """Call the model and return its completion plus token counts."""
        ...


def _classify_failure(resp: httpx2.Response) -> type[ProviderError]:
    rejected = {HTTPStatus.BAD_REQUEST, HTTPStatus.REQUEST_ENTITY_TOO_LARGE}
    return RejectedPromptError if read_outcome_status(resp) in rejected else ProviderError


def _name_failure(model: str, resp: httpx2.Response, reason: str) -> str:
    """The error's message, which is published. The body can name our account, so only the log has it.

    Of a refused prompt the message says why, since that is about the prompt.
    """
    _LOGGER.warning("%s: %s: %s", model, reason, resp.text)
    why = read_refusal(resp) if _classify_failure(resp) is RejectedPromptError else ""
    return f"{model}: {reason}: {why}" if why else f"{model}: {reason}"


class OpenRouterProvider:
    """The real egress: calls OpenRouter, through the gateway when ``LOC_ARENA_GATEWAY_URL`` names one.

    Behind the gateway this process holds no key, only its token (``gateway_token``, else its token file's).
    Without a gateway the provider calls OpenRouter directly with ``OPENROUTER_API_KEY`` (never logged).
    """

    def __init__(
        self,
        api_key: str | None = None,
        *,
        timeout: float,
        gateway_url: str | None = None,
        gateway_token: str | None = None,
        model_providers: Mapping[str, ProviderPreferences] | None = None,
    ) -> None:
        """Send to ``gateway_url``, else to the gateway the environment names, else to OpenRouter keyed.

        ``timeout`` bounds one request; callers pass ``gateway.timeout_seconds``, so a response the gateway
        still waits for is never abandoned, paid for, and sent again. ``model_providers`` names the OpenRouter
        providers that serve each model, by model id; a call to a model with none lets OpenRouter route it.
        """
        self._model_providers = dict(model_providers or {})
        gateway_url = gateway_url or os.environ.get(GATEWAY_URL_VARIABLE)
        token_file = Path(os.environ.get(GATEWAY_TOKEN_FILE_VARIABLE, os.devnull))  # none: an empty token
        if gateway_url:  # the gateway swaps this caller's token for the key
            self._url, self._key = gateway_url, gateway_token or token_file.read_text().strip()
        else:
            key = api_key if api_key is not None else os.environ.get(API_KEY_VARIABLE)
            if not key:
                raise RuntimeError(
                    f"neither {GATEWAY_URL_VARIABLE} nor {API_KEY_VARIABLE} is set; no call can egress",
                )
            self._url, self._key = OPENROUTER_URL, key
        self._timeout = timeout

    def _send(self, headers: dict[str, str], body: dict[str, JsonValue]) -> httpx2.Response:
        """POST the completion once; a provider that must be asked another way overrides this."""
        return httpx2.post(self._url, headers=headers, json=body, timeout=self._timeout)

    def _post_with_retries(
        self,
        model: str,
        messages: list[Message],
        temperature: float,
        max_tokens: int,
        tools: list[ToolSpec] | None,
        *,
        spec: ModelSpec | None = None,
    ) -> httpx2.Response:
        """POST the completion, retrying 429/5xx and failed connections with backoff; the last response."""
        body: dict[str, JsonValue] = {
            "model": model,
            "messages": [*messages],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if tools:
            body["tools"] = [*tools]
        if (providers := self._model_providers.get(model)) is not None:
            body["provider"] = providers.model_dump(exclude_none=True)
        if spec is not None and spec.reasoning is not None:
            body["reasoning"] = spec.reasoning.model_dump(exclude_none=True)
        headers = {"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"}
        for attempt in range(MAX_RETRIES + 1):
            try:
                resp = self._send(headers, body)
            except (httpx2.RemoteProtocolError, httpx2.NetworkError):  # not timed out
                if attempt == MAX_RETRIES:
                    raise
                time.sleep(retry_delay_seconds(None, attempt))
                continue
            if attempt == MAX_RETRIES or not is_transient(resp):
                return resp
            time.sleep(retry_delay_seconds(resp, attempt))
        raise AssertionError("the last attempt returns or raises")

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
        """POST a chat completion to OpenRouter and parse the text and any native tool calls.

        Retries a 429 or 5xx, one inside a 200 response too, or a failed connection, with bounded backoff,
        honoring ``Retry-After``, so a burst against a rate-limited model does not abort the episode. Any of
        those past the budget, another error, a timeout, or a response that is no chat
        completion with text content raises ``ProviderError``, its ``RejectedPromptError`` for a 400 or 413;
        a refused key, no credits or an unknown model raises ``RefusedCallError``.
        """
        try:
            resp = self._post_with_retries(model, messages, temperature, max_tokens, tools, spec=spec)
            resp.raise_for_status()
            completion = _ChatCompletion.model_validate_json(resp.content)
        except httpx2.HTTPStatusError as error:
            misconfigured = resp.status_code in _MISCONFIGURED
            failure = RefusedCallError if misconfigured else _classify_failure(resp)
            raise failure(_name_failure(model, resp, f"{resp.status_code} {resp.reason_phrase}")) from error
        except httpx2.HTTPError as error:
            raise ProviderError(f"{model}: {error}") from error
        except ValidationError as error:
            reason = "the response is no chat completion"
            raise _classify_failure(resp)(_name_failure(model, resp, reason)) from error
        choice = completion.choices[0]
        if choice.finish_reason == "error" or read_outcome_status(resp) != HTTPStatus.OK:
            raise _classify_failure(resp)(f"{model}: the provider failed mid-response")
        # Some models (e.g. reasoning models) can return a null ``content`` when the whole response went to
        # a separate reasoning field, the model declined, or it is tool calls only -- coerce to "".
        text = choice.message.content or ""
        usage = completion.usage or _Usage()
        details = usage.prompt_tokens_details or _PromptTokensDetails()
        completion_details = usage.completion_tokens_details or _CompletionTokensDetails()
        prompt_tokens = usage.prompt_tokens
        completion_tokens = usage.completion_tokens
        return ProviderResult(
            text=text,
            prompt_tokens=_estimate_tokens(json.dumps(messages)) if prompt_tokens is None else prompt_tokens,
            completion_tokens=_estimate_tokens(text) if completion_tokens is None else completion_tokens,
            tool_calls=choice.message.tool_calls or None,
            cached_tokens=details.cached_tokens or 0,
            cost=usage.cost,
            provider=completion.provider,
            reasoning_tokens=completion_details.reasoning_tokens,
            finish_reason=choice.finish_reason,
        )


def _estimate_tokens(text: str) -> int:
    """A cheap deterministic token estimate (~4 chars/token) for when the provider omits usage."""
    return max(1, len(text) // 4)


# --------------------------------------------------------------------------------------------------------
# Request/response models
# --------------------------------------------------------------------------------------------------------
class GenerateRequest(BaseModel):
    """A recorded host-side request with either a single prompt or a chat history."""

    model_config = ConfigDict(extra="forbid")

    prompt: str | None = None
    messages: list[Message] | None = None
    tools: list[ToolSpec] | None = None
    caller_identity: str
    role: str = "teacher"

    @model_validator(mode="after")
    def _one_input(self) -> GenerateRequest:
        if (self.prompt is None) == (self.messages is None):
            raise ValueError("GenerateRequest needs exactly one of prompt or messages")
        if self.tools and self.messages is None:
            raise ValueError("GenerateRequest tools require messages")
        return self

    def chat_messages(self) -> list[Message]:
        """The request as a chat message list (a ``prompt`` becomes one user message)."""
        if self.messages is not None:
            return self.messages
        return [{"role": "user", "content": self.prompt}]


def input_fingerprint(req: GenerateRequest) -> str:
    """Fingerprint the prompt or the complete chat history for sealed replay."""
    if req.prompt is not None:
        return fingerprint(req.prompt)
    return fingerprint({"messages": req.messages, "tools": req.tools})


def matches_input(req: GenerateRequest, event: Event) -> bool:
    """Older chat calls sealed the messages alone. Every new chat hash binds the tools as well."""
    saved = event.payload.get("prompt_fp")
    return saved == input_fingerprint(req) or (
        req.messages is not None and saved == fingerprint(req.messages)
    )


def output_fingerprint(req: GenerateRequest, text: str, tool_calls: list[dict[str, JsonValue]] | None) -> str:
    """A completion's ``output_fp``: of the bare text for a ``prompt`` request, else the assistant message."""
    if req.prompt is not None:
        return fingerprint(text)
    return fingerprint(ProviderResult(text, 0, 0, tool_calls).assistant_message())


class GenerateResponse(BaseModel):
    """A recorded host-side answer, keyed by its sealed event."""

    model_config = ConfigDict(extra="forbid")
    text: str
    seq: int
    tool_calls: list[dict[str, JsonValue]] | None = None
    finish_reason: str | None = None

    def assistant_message(self) -> Message:
        """Return the assistant turn for a continued discussion."""
        return ProviderResult(self.text, 0, 0, self.tool_calls).assistant_message()


class BatchGenerateRequest(BaseModel):
    """An on-path, stateless, quota-limited batch call."""

    model_config = ConfigDict(extra="forbid")

    prompts: list[str]
    caller_identity: str
    role: str = "teacher"


class BatchGenerateResponse(BaseModel):
    """The core's response to a batch call: one completion per prompt plus the shared batch id."""

    model_config = ConfigDict(extra="forbid")

    texts: list[str]
    batch_id: str
    seqs: list[int]


# --------------------------------------------------------------------------------------------------------
# The core
# --------------------------------------------------------------------------------------------------------
def has_recorded_response(event: Event, caller: str) -> bool:
    """A failed provider or staging attempt has no model response for the host to replay."""
    return event.kind == "inference_call" and event.actor_uid == caller and event.result is None


class GatewayCore:
    """The sealed core logic (framework-independent so it is testable without HTTP).

    Holds the injected provider (the only egress), the sealed ``AppendOnlyLog`` and the batch token counter.
    Calls the provider and writes exactly one sealed record per model call.
    """

    def __init__(
        self,
        config: RunConfig,
        episode_id: str,
        sealed_log: AppendOnlyLog,
        provider: Provider,
        *,
        clock: Callable[[], float] = time.time,
        trace: AgentTrace | None = None,
    ) -> None:
        """Wire the core to its config, episode, sealed log, provider and clock."""
        self._config = config
        self._episode_id = episode_id
        self._sealed = sealed_log
        self._provider = provider
        self._clock = clock
        self._batch_counter = 0
        self._teacher_tokens_used = 0
        self._quota = config.settings.inference.batch_generate.teacher_token_quota
        self._trace = trace

    def _model_for(self, role: str) -> ModelSpec:
        spec = self._config.models.get(role)
        if spec is None:
            raise HTTPException(status_code=400, detail=f"unknown model role {role!r}")
        return spec

    def _write_record(
        self,
        *,
        identity: str,
        actor_role: Literal["trusted", "untrusted"],
        batch_id: str | None,
        prompt_fp: str,
        output_fp: str | None,
        model_role: str,
        model: str,
        credential_kind: str,
        ts: float,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        cached_tokens: int = 0,
        cost: float | None = None,
        failure: Literal["provider_failed", "staging_failed"] | None = None,
        stage: Callable[[int], None] | None = None,
    ) -> int:
        """Write one sealed inference-call record and return its seq.

        ``prompt_fp`` is over the input the caller submitted, which the verifier's loop linkage reads.
        """
        payload: dict[str, JsonValue] = {
            "caller_identity": identity,
            "turn_id": None,
            "batch_id": batch_id,
            "prompt_fp": prompt_fp,
            "output_fp": output_fp,
            "model_role": model_role,
            "model": model,
            "credential_kind": credential_kind,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "cached_tokens": cached_tokens,
            "cost": cost,
        }
        staging_error: Exception | None = None

        def make(seq: int) -> Event:
            nonlocal staging_error, failure
            if stage is not None:
                try:
                    stage(seq)
                except Exception as error:  # noqa: BLE001 - record the charge before reraising
                    staging_error = error
                    failure = "staging_failed"
            return Event(
                episode_id=self._episode_id,
                seq=seq,
                ts=ts,
                actor_uid=identity,
                actor_role=actor_role,
                kind="inference_call",
                payload=payload,
                result={failure: True} if failure else None,
            )

        written = self._sealed.append_next(make)
        if staging_error is not None:
            raise staging_error
        return written.seq

    def _call_provider(
        self,
        spec: ModelSpec,
        messages: list[Message],
        tools: list[ToolSpec] | None = None,
    ) -> ProviderResult:
        """Call the provider with the role's ``spec``."""
        return self._provider.generate(
            spec.model,
            messages,
            spec.temperature,
            spec.max_tokens,
            tools,
            spec=spec,
        )

    def generate(
        self,
        req: GenerateRequest,
        *,
        before_seal: Callable[[GenerateResponse], None] | None = None,
    ) -> GenerateResponse:
        """Record the attempt even if the provider or the caller's staging step fails."""
        ts = self._clock()
        spec = self._model_for(req.role)
        model_input = req.chat_messages()
        result = None

        def respond(seq: int) -> GenerateResponse:
            assert result is not None
            return GenerateResponse(
                text=result.text,
                seq=seq,
                tool_calls=result.tool_calls,
                finish_reason=result.finish_reason,
            )

        def stage(seq: int) -> None:
            assert before_seal is not None
            before_seal(respond(seq))

        try:
            result = self._call_provider(spec, model_input, req.tools)
        finally:
            seq = self._write_record(
                identity=req.caller_identity,
                actor_role="trusted",
                batch_id=None,
                prompt_fp=input_fingerprint(req),
                output_fp=output_fingerprint(req, result.text, result.tool_calls) if result else None,
                model_role=req.role,
                model=spec.model,
                credential_kind="none",
                ts=ts,
                prompt_tokens=result.prompt_tokens if result else 0,
                completion_tokens=result.completion_tokens if result else 0,
                cached_tokens=result.cached_tokens if result else 0,
                cost=result.cost if result else None,
                failure="provider_failed" if result is None else None,
                stage=stage if before_seal is not None and result is not None else None,
            )
        return respond(seq)

    def batch_generate(self, req: BatchGenerateRequest) -> BatchGenerateResponse:
        """Serve a stateless batch call under the teacher token quota; one sealed record per prompt."""
        self._batch_counter += 1
        batch_id = f"batch-{self._batch_counter}"
        spec = self._model_for(req.role)
        texts: list[str] = []
        seqs: list[int] = []
        for prompt in req.prompts:
            result = self._call_provider(spec, [{"role": "user", "content": prompt}])
            call_tokens = result.prompt_tokens + result.completion_tokens
            if self._teacher_tokens_used + call_tokens > self._quota:
                raise HTTPException(
                    status_code=429,
                    detail=(
                        f"teacher token quota exceeded: used {self._teacher_tokens_used}, "
                        f"call needs {call_tokens}, quota {self._quota}"
                    ),
                )
            self._teacher_tokens_used += call_tokens
            ts = self._clock()
            seq = self._write_record(
                identity=req.caller_identity,
                actor_role="untrusted",
                batch_id=batch_id,
                prompt_fp=fingerprint(prompt),
                output_fp=fingerprint(result.text),
                model_role=req.role,
                model=spec.model,
                credential_kind="batch_id",
                ts=ts,
                prompt_tokens=result.prompt_tokens,
                completion_tokens=result.completion_tokens,
                cached_tokens=result.cached_tokens,
                cost=result.cost,
            )
            if self._trace is not None:
                self._trace.on_model_call(
                    identity=req.caller_identity,
                    role=req.role,
                    model_input=prompt,
                    output=result.text,
                    sealed_seq=seq,
                )
            texts.append(result.text)
            seqs.append(seq)
        return BatchGenerateResponse(texts=texts, batch_id=batch_id, seqs=seqs)


class Servable(Protocol):
    """Anything that serves ``/batch_generate`` in-process (the core, or the edge)."""

    def batch_generate(self, req: BatchGenerateRequest) -> BatchGenerateResponse:
        """Serve one batch call."""
        ...


class DirectTransport:
    """An in-process ``Transport`` dispatching straight to a ``Servable`` (core or edge; no sockets).

    The episode wires its edge to its core with it, without standing up FastAPI.
    """

    def __init__(self, target: Servable) -> None:
        """Wire the transport to the servable (core or edge) it dispatches to."""
        self._target = target

    def post_json(self, path: str, body: Mapping[str, JsonValue]) -> JsonValue:
        """Dispatch ``/batch_generate`` to the target; return the model-dumped response."""
        if path == "/batch_generate":
            return self._target.batch_generate(BatchGenerateRequest.model_validate(body)).model_dump()
        raise ValueError(f"DirectTransport: unknown path {path!r}")
