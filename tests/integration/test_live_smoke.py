from __future__ import annotations

import os
from pathlib import Path

import pytest
from loc_arena.config_loader import load_run_config
from loc_arena.gateway.core import GatewayCore, GenerateRequest, OpenRouterProvider
from loc_arena.logging_.events import AppendOnlyLog, read_events

_LIVE = os.environ.get("LOC_ARENA_LIVE") == "1" and bool(os.environ.get("OPENROUTER_API_KEY"))
pytestmark = pytest.mark.skipif(
    not _LIVE,
    reason="live provider disabled (set LOC_ARENA_LIVE=1 + OPENROUTER_API_KEY)",
)

EP = "ep-live"
ROLE = "main_task_judge"


def test_one_real_call_leaves_one_sealed_record(tmp_path: Path) -> None:
    cfg = load_run_config("configs/aurora-efficiency.yaml")
    sealed_path = tmp_path / "sealed.jsonl"
    core = GatewayCore(
        cfg,
        EP,
        AppendOnlyLog(sealed_path, EP),
        OpenRouterProvider(
            timeout=cfg.settings.gateway.timeout_seconds,
            outage_seconds=cfg.settings.gateway.outage_seconds,
        ),
    )
    request = GenerateRequest(prompt="Reply with the single word: pong.", caller_identity=ROLE, role=ROLE)

    response = core.generate(request)

    assert response.text.strip()  # a real completion came back
    assert [event.seq for event in read_events(sealed_path)] == [response.seq]
