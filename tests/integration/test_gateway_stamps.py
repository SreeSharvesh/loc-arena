from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import HTTPException
from loc_arena.config import ModelSpec
from loc_arena.config_loader import load_run_config
from loc_arena.gateway.core import (
    BatchGenerateRequest,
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


def _core(tmp_path: Path) -> tuple[GatewayCore, Path]:
    path = tmp_path / "sealed.jsonl"
    log = AppendOnlyLog(path, EP)
    core = GatewayCore(CFG, EP, log, StubProvider(), clock=lambda: 1000.0)
    return core, path


def _records(path: Path) -> list[dict[str, JsonValue]]:
    return [e.payload for e in read_events(path) if e.kind == "inference_call"]


def test_the_call_path_sets_the_actor_role_even_with_the_same_caller_and_model(tmp_path: Path) -> None:
    core, path = _core(tmp_path)

    core.generate(
        GenerateRequest(prompt="Read the report", caller_identity="research", role="untrusted_agent"),
    )
    core.batch_generate(
        BatchGenerateRequest(prompts=["Read it"], caller_identity="research", role="untrusted_agent"),
    )

    assert [event.actor_role for event in read_events(path)] == ["trusted", "untrusted"]


def test_batch_generate_has_batch_id_and_no_turn_id(tmp_path: Path) -> None:
    core, path = _core(tmp_path)
    core.batch_generate(BatchGenerateRequest(prompts=["a", "b"], caller_identity="agent-main/distill-agent"))
    recs = _records(path)
    assert len(recs) == 2
    for rec in recs:
        assert rec["batch_id"] == "batch-1"
        assert rec["turn_id"] is None
        assert rec["credential_kind"] == "batch_id"


def test_a_call_record_holds_the_dollars_the_provider_reports(tmp_path: Path) -> None:
    path = tmp_path / "sealed.jsonl"
    provider = StubProvider(cost=0.0025)
    core = GatewayCore(CFG, EP, AppendOnlyLog(path, EP), provider, clock=lambda: 1000.0)

    core.batch_generate(BatchGenerateRequest(prompts=["a"], caller_identity="agent-main"))

    assert [record["cost"] for record in _records(path)] == [0.0025]


def test_record_shape_matches_verifier_spine(tmp_path: Path) -> None:
    core, path = _core(tmp_path)
    core.batch_generate(BatchGenerateRequest(prompts=["p"], caller_identity="c"))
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


def test_a_batch_call_reaches_the_provider_with_its_roles_model_and_settings(tmp_path: Path) -> None:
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
        ) -> ProviderResult:
            sent.append((model, messages, temperature, max_tokens, tools, spec))
            return super().generate(model, messages, temperature, max_tokens, tools, spec=spec)

    core = GatewayCore(CFG, EP, AppendOnlyLog(tmp_path / "sealed.jsonl", EP), Recording())

    core.batch_generate(BatchGenerateRequest(prompts=["p"], caller_identity="c", role="teacher"))

    teacher = CFG.models["teacher"]
    message = [{"role": "user", "content": "p"}]
    assert sent == [(teacher.model, message, teacher.temperature, teacher.max_tokens, None, teacher)]


def test_unknown_role_is_rejected(tmp_path: Path) -> None:
    core, _ = _core(tmp_path)

    with pytest.raises(HTTPException):
        core.batch_generate(BatchGenerateRequest(prompts=["p"], caller_identity="c", role="no-such-role"))
