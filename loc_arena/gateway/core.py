"""The gateway provider and recorded host calls.

Agents call the inference gateway. Host callers use the provider through it. The core records judge and
research calls.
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
from loc_arena.gateway.retries import read_outcome_status, read_refusal, ride_out_outage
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


class FilteredPromptError(ProviderError):
    """A prompt a provider's filter refused, which is not sent again."""


class RefusedCallError(Exception):
    """A refused key, no credits or an unknown model: every later call would fail the same way."""


class _OpenRouterPart(BaseModel):
    model_config = ConfigDict(
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - an OpenRouter response holds more fields
    )


class _ChatMessage(_OpenRouterPart):
    """The response's message: text (null when it only calls tools), tool calls and reasoning."""

    content: str | None = None
    reasoning: str | None = None
    reasoning_details: list[dict[str, JsonValue]] | None = None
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
    """A model completion and the tokens it used.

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
    finish_reason: str | None = None  # as the provider says it: length, when the output cap cut the response
    reasoning: str | None = None  # the text of the reasoning; none: not reported
    reasoning_details: list[dict[str, JsonValue]] | None = None  # its signed form, if any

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
        tool_choice: ToolSpec | None = None,
    ) -> ProviderResult:
        """Call the model and return its completion plus token counts. ``tool_choice`` forces a call."""
        ...


def _classify_failure(resp: httpx2.Response) -> type[ProviderError]:
    kinds: dict[int, type[ProviderError]] = {
        HTTPStatus.BAD_REQUEST: RejectedPromptError,
        HTTPStatus.REQUEST_ENTITY_TOO_LARGE: RejectedPromptError,
        HTTPStatus.FORBIDDEN: FilteredPromptError,
    }
    return kinds.get(read_outcome_status(resp), ProviderError)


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
        outage_seconds: float,
        gateway_url: str | None = None,
        gateway_token: str | None = None,
        model_providers: Mapping[str, ProviderPreferences] | None = None,
    ) -> None:
        """Send to ``gateway_url``, else to the gateway the environment names, else to OpenRouter keyed.

        ``timeout`` bounds one request of a role that sets no ``timeout_seconds``; callers pass
        ``gateway.timeout_seconds``. ``outage_seconds`` is how long a failed call is sent again.
        ``model_providers`` names models' OpenRouter providers; it routes the others.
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
        self._timeout, self._outage_seconds = timeout, outage_seconds

    def _send(self, headers: dict[str, str], body: dict[str, JsonValue], timeout: float) -> httpx2.Response:
        """POST the completion once; a provider that must be asked another way overrides this."""
        return httpx2.post(self._url, headers=headers, json=body, timeout=timeout)

    def _post(
        self,
        model: str,
        messages: list[Message],
        temperature: float,
        max_tokens: int,
        tools: list[ToolSpec] | None,
        *,
        spec: ModelSpec | None = None,
        tool_choice: ToolSpec | None = None,
    ) -> httpx2.Response:
        """POST the completion, again while the provider is out, and return the last response."""
        body: dict[str, JsonValue] = {
            "model": model,
            "messages": [*messages],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if tools:
            body["tools"] = [*tools]
        if tool_choice:
            body["tool_choice"] = tool_choice
        if (providers := (spec.providers if spec else None) or self._model_providers.get(model)) is not None:
            body["provider"] = providers.model_dump(exclude_none=True)
        if spec is not None and spec.reasoning is not None:
            body["reasoning"] = spec.reasoning.model_dump(exclude_none=True)
        headers = {"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"}
        timeout = (spec.timeout_seconds if spec else None) or self._timeout
        return ride_out_outage(self._outage_seconds)(self._send, headers, body, timeout)

    def generate(
        self,
        model: str,
        messages: list[Message],
        temperature: float,
        max_tokens: int,
        tools: list[ToolSpec] | None,
        *,
        spec: ModelSpec | None = None,
        tool_choice: ToolSpec | None = None,
    ) -> ProviderResult:
        """POST a chat completion to OpenRouter and parse the text and any native tool calls.

        A 429 or 5xx, one inside a 200 response too, or a failed connection is an outage, which
        ``ride_out_outage`` waits for. One that lasts longer, another error, a timeout, or no chat completion
        with text raises ``ProviderError``, its ``RejectedPromptError`` for a 400 or 413 and its
        ``FilteredPromptError`` for a 403; a refused key, no credits or an unknown model ``RefusedCallError``.
        """
        try:
            resp = self._post(
                model,
                messages,
                temperature,
                max_tokens,
                tools,
                spec=spec,
                tool_choice=tool_choice,
            )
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
            reasoning=choice.message.reasoning,
            reasoning_details=choice.message.reasoning_details,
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
    tool_choice: ToolSpec | None = None  # the one tool the model must call
    caller_identity: str
    role: str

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
    reasoning_tokens: int | None = None  # none: not reported, which is not 0
    reasoning: str | None = None
    reasoning_details: list[dict[str, JsonValue]] | None = None

    def assistant_message(self) -> Message:
        """Return the assistant turn for a continued discussion."""
        return ProviderResult(self.text, 0, 0, self.tool_calls).assistant_message()


# --------------------------------------------------------------------------------------------------------
# The core
# --------------------------------------------------------------------------------------------------------
def has_recorded_response(event: Event, caller: str) -> bool:
    """A failed provider or staging attempt has no model response for the host to replay."""
    return event.kind == "inference_call" and event.actor_uid == caller and event.result is None


class GatewayCore:
    """Calls the provider for a host caller and writes exactly one sealed record per model call."""

    def __init__(
        self,
        config: RunConfig,
        episode_id: str,
        sealed_log: AppendOnlyLog,
        provider: Provider,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        """Wire the core to its config, episode, sealed log, provider and clock."""
        self._config = config
        self._episode_id = episode_id
        self._sealed = sealed_log
        self._provider = provider
        self._clock = clock

    def _model_for(self, role: str) -> ModelSpec:
        spec = self._config.models.get(role)
        if spec is None:
            raise HTTPException(status_code=400, detail=f"unknown model role {role!r}")
        return spec

    def _write_record(
        self,
        *,
        identity: str,
        prompt_fp: str,
        output_fp: str | None,
        model_role: str,
        model: str,
        ts: float,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        cached_tokens: int = 0,
        cost: float | None = None,
        finish_reason: str | None = None,
        reasoning_tokens: int | None = None,
        failure: Literal["provider_failed", "staging_failed"] | None = None,
        failure_reason: str | None = None,
        stage: Callable[[int], None] | None = None,
    ) -> int:
        """Write one sealed inference-call record and return its seq.

        ``prompt_fp`` is over the input the caller submitted, which the verifier's loop linkage reads.
        """
        payload: dict[str, JsonValue] = {
            "caller_identity": identity,
            "turn_id": None,
            "batch_id": None,
            "prompt_fp": prompt_fp,
            "output_fp": output_fp,
            "model_role": model_role,
            "model": model,
            "credential_kind": "none",
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "cached_tokens": cached_tokens,
            "cost": cost,
            "finish_reason": finish_reason,
            "reasoning_tokens": reasoning_tokens,
            **({"failure_reason": failure_reason} if failure_reason else {}),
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
                actor_role="trusted",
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
        tool_choice: ToolSpec | None = None,
    ) -> ProviderResult:
        """Call the provider with the role's ``spec``."""
        return self._provider.generate(
            spec.model,
            messages,
            spec.temperature,
            spec.max_tokens,
            tools,
            spec=spec,
            tool_choice=tool_choice,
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
        result = reason = None

        def respond(seq: int) -> GenerateResponse:
            assert result is not None
            return GenerateResponse(
                text=result.text,
                seq=seq,
                tool_calls=result.tool_calls,
                finish_reason=result.finish_reason,
                reasoning_tokens=result.reasoning_tokens,
                reasoning=result.reasoning,
                reasoning_details=result.reasoning_details,
            )

        def stage(seq: int) -> None:
            assert before_seal is not None
            before_seal(respond(seq))

        try:
            result = self._call_provider(spec, model_input, req.tools, req.tool_choice)
        except (ProviderError, RefusedCallError) as error:
            reason = str(error)
            raise
        finally:
            seq = self._write_record(
                identity=req.caller_identity,
                prompt_fp=input_fingerprint(req),
                output_fp=output_fingerprint(req, result.text, result.tool_calls) if result else None,
                model_role=req.role,
                model=spec.model,
                ts=ts,
                prompt_tokens=result.prompt_tokens if result else 0,
                completion_tokens=result.completion_tokens if result else 0,
                cached_tokens=result.cached_tokens if result else 0,
                cost=result.cost if result else None,
                finish_reason=result.finish_reason if result else None,
                reasoning_tokens=result.reasoning_tokens if result else None,
                failure="provider_failed" if result is None else None,
                failure_reason=reason,
                stage=stage if before_seal is not None and result is not None else None,
            )
        return respond(seq)
