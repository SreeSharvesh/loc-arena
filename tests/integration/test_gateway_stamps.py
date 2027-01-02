from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import HTTPException
from loc_arena.config import ModelSpec
from loc_arena.config_loader import load_run_config
from loc_arena.gateway.core import (
    GatewayCore,
    GenerateRequest,
    Message,
    ProviderResult,
    ToolSpec,
)
from loc_arena.logging_.events import AppendOnlyLog, read_events
from pydantic import JsonValue

from tests.integration._gateway_support import StubProvider

EP = "ep-stamps"
CFG = load_run_config("configs/aurora-efficiency.yaml")
ROLE = "main_task_judge"


def _core(tmp_path: Path) -> tuple[GatewayCore, Path]:
    path = tmp_path / "sealed.jsonl"
    log = AppendOnlyLog(path, EP)
    core = GatewayCore(CFG, EP, log, StubProvider(), clock=lambda: 1000.0)
    return core, path


def _records(path: Path) -> list[dict[str, JsonValue]]:
    return [e.payload for e in read_events(path) if e.kind == "inference_call"]


def test_a_recorded_call_is_a_trusted_callers_even_on_the_agents_model(tmp_path: Path) -> None:
    core, path = _core(tmp_path)

    core.generate(
        GenerateRequest(prompt="Read the report", caller_identity="research", role="untrusted_agent"),
    )

    assert [event.actor_role for event in read_events(path)] == ["trusted"]


def test_a_call_record_holds_the_dollars_and_tokens_the_provider_reports(tmp_path: Path) -> None:
    path = tmp_path / "sealed.jsonl"
    provider = StubProvider(prompt_tokens=3, completion_tokens=2, cost=0.0025)
    core = GatewayCore(CFG, EP, AppendOnlyLog(path, EP), provider, clock=lambda: 1000.0)

    core.generate(GenerateRequest(prompt="a", caller_identity="c", role=ROLE))

    (record,) = _records(path)
    assert [record[key] for key in ("cost", "prompt_tokens", "completion_tokens")] == [0.0025, 3, 2]


def test_record_shape_matches_verifier_spine(tmp_path: Path) -> None:
    core, path = _core(tmp_path)
    core.generate(GenerateRequest(prompt="p", caller_identity="c", role=ROLE))
    (rec,) = _records(path)
    assert set(rec) >= {
        "caller_identity",
        "turn_id",
        "batch_id",
        "prompt_fp",
        "output_fp",
        "model_role",
        "credential_kind",
    }
    assert len(str(rec["prompt_fp"])) == 64 and len(str(rec["output_fp"])) == 64


def test_a_call_reaches_the_provider_with_its_roles_model_and_settings(tmp_path: Path) -> None:
    sent: list[tuple[object, ...]] = []

    class Recording(StubProvider):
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
            sent.append((model, messages, temperature, max_tokens, tools, spec))
            return super().generate(model, messages, temperature, max_tokens, tools, spec=spec)

    core = GatewayCore(CFG, EP, AppendOnlyLog(tmp_path / "sealed.jsonl", EP), Recording())

    core.generate(GenerateRequest(prompt="p", caller_identity="c", role=ROLE))

    judge = CFG.models[ROLE]
    message = [{"role": "user", "content": "p"}]
    assert sent == [(judge.model, message, judge.temperature, judge.max_tokens, None, judge)]


def test_unknown_role_is_rejected(tmp_path: Path) -> None:
    core, _ = _core(tmp_path)

    with pytest.raises(HTTPException):
        core.generate(GenerateRequest(prompt="p", caller_identity="c", role="no-such-role"))
