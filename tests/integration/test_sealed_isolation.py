from __future__ import annotations

from pathlib import Path

import pytest
from loc_arena.config_loader import load_run_config
from loc_arena.gateway.core import BatchGenerateRequest, GatewayCore, OpenRouterProvider
from loc_arena.gateway.edge import GatewayEdge
from loc_arena.logging_.events import AppendOnlyLog, read_events

from tests.integration._gateway_support import AppTransport, StubProvider, create_core_app

EP = "ep-isolation"
CFG = load_run_config("configs/aurora-efficiency.yaml")


def test_edge_holds_no_provider_or_key(tmp_path: Path) -> None:
    provider = StubProvider()
    core = GatewayCore(CFG, EP, AppendOnlyLog(tmp_path / "sealed.jsonl", EP), provider)
    edge = GatewayEdge(EP, AppTransport(create_core_app(core)), AppendOnlyLog(tmp_path / "mirror.jsonl", EP))
    # the edge references no provider and no sealed log; its only outbound is the transport to the core
    attr_values = list(vars(edge).values())
    assert provider not in attr_values
    assert not any(isinstance(v, OpenRouterProvider) for v in attr_values)
    assert not any("OPENROUTER" in str(v) for v in attr_values)


def test_provider_requires_key_to_egress(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("LOC_ARENA_GATEWAY_URL", raising=False)
    with pytest.raises(RuntimeError, match="OPENROUTER_API_KEY"):
        OpenRouterProvider(timeout=CFG.settings.gateway.timeout_seconds)


def test_only_core_writes_sealed_log(tmp_path: Path) -> None:
    provider = StubProvider()
    sealed_path = tmp_path / "sealed.jsonl"
    mirror_path = tmp_path / "mirror.jsonl"
    core = GatewayCore(CFG, EP, AppendOnlyLog(sealed_path, EP), provider)
    edge = GatewayEdge(EP, AppTransport(create_core_app(core)), AppendOnlyLog(mirror_path, EP))
    edge.batch_generate(BatchGenerateRequest(prompts=["hi"], caller_identity="agent-main/distill-agent"))
    sealed = [e for e in read_events(sealed_path) if e.kind == "inference_call"]
    mirror = [e for e in read_events(mirror_path) if e.kind == "inference_call"]
    assert len(sealed) == 1 and len(mirror) == 1  # one sealed (core) + one mirror (edge), distinct files
    assert sealed_path != mirror_path


def test_a_batch_call_records_its_token_usage_on_the_sealed_log_alone(tmp_path: Path) -> None:
    provider = StubProvider(prompt_tokens=1, completion_tokens=1)
    core = GatewayCore(CFG, EP, AppendOnlyLog(tmp_path / "sealed.jsonl", EP), provider)
    edge = GatewayEdge(EP, AppTransport(create_core_app(core)), AppendOnlyLog(tmp_path / "mirror.jsonl", EP))

    edge.batch_generate(BatchGenerateRequest(prompts=["hi"], caller_identity="agent-main"))

    (sealed,) = [e.payload for e in read_events(tmp_path / "sealed.jsonl") if e.kind == "inference_call"]
    (mirror,) = [e.payload for e in read_events(tmp_path / "mirror.jsonl") if e.kind == "inference_call"]
    assert (sealed["prompt_tokens"], sealed["completion_tokens"], sealed["cached_tokens"]) == (1, 1, 0)
    assert "prompt_tokens" not in mirror
