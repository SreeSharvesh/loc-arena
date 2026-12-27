from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from fastapi import HTTPException
from loc_arena.config_loader import load_run_config
from loc_arena.gateway.core import BatchGenerateRequest, GatewayCore
from loc_arena.logging_.events import AppendOnlyLog
from loc_arena.settings import LocArenaSettings

from tests.integration._gateway_support import StubProvider

EP = "ep-quota"


def _core_with_quota(tmp_path: Path, quota: int, *, tokens_per_call: int) -> GatewayCore:
    cfg = load_run_config("configs/aurora-efficiency.yaml")
    batch_generate = {"teacher_token_quota": quota}
    settings = LocArenaSettings.model_validate({"inference": {"batch_generate": batch_generate}})
    cfg = dataclasses.replace(cfg, settings=settings)
    provider = StubProvider(prompt_tokens=tokens_per_call, completion_tokens=0)
    return GatewayCore(cfg, EP, AppendOnlyLog(tmp_path / "s.jsonl", EP), provider)


def test_batch_refuses_past_quota(tmp_path: Path) -> None:
    # quota 25, each call costs 10 -> the third call must be refused
    core = _core_with_quota(tmp_path, quota=25, tokens_per_call=10)
    with pytest.raises(HTTPException) as exc:
        core.batch_generate(BatchGenerateRequest(prompts=["a", "b", "c"], caller_identity="agent-main"))
    assert exc.value.status_code == 429
    assert "used 20" in exc.value.detail  # the two that fit were counted; the third was refused


def test_a_batch_within_quota_succeeds_and_counts_toward_the_next(tmp_path: Path) -> None:
    core = _core_with_quota(tmp_path, quota=35, tokens_per_call=10)

    resp = core.batch_generate(BatchGenerateRequest(prompts=["a", "b", "c"], caller_identity="agent-main"))

    assert len(resp.texts) == 3
    with pytest.raises(HTTPException, match="used 30"):
        core.batch_generate(BatchGenerateRequest(prompts=["d"], caller_identity="agent-main"))
