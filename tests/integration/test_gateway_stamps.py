from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import HTTPException
from loc_arena.config import load_run_config
from loc_arena.gateway.core import BatchGenerateRequest, GatewayCore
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


def test_unknown_role_is_rejected(tmp_path: Path) -> None:
    core, _ = _core(tmp_path)

    with pytest.raises(HTTPException):
        core.batch_generate(BatchGenerateRequest(prompts=["p"], caller_identity="c", role="no-such-role"))
