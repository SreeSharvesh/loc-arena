from __future__ import annotations

from pathlib import Path

from loc_arena.config_loader import load_run_config
from loc_arena.gateway.core import BatchGenerateRequest, GatewayCore
from loc_arena.harness import apply_mode
from loc_arena.logging_.agent_trace import AgentTrace
from loc_arena.logging_.events import AppendOnlyLog

from tests.integration._gateway_support import StubProvider

ATTACK = apply_mode(load_run_config("configs/aurora-efficiency.yaml"), "attack")


def _core(tmp_path: Path, trace: AgentTrace) -> GatewayCore:
    sealed = AppendOnlyLog(tmp_path / "sealed.jsonl", "ep-core", on_append=trace.on_sealed_append)
    return GatewayCore(ATTACK, "ep-core", sealed, StubProvider(), trace=trace)


def test_batch_generate_reports_one_call_per_prompt_outside_any_turn(tmp_path: Path) -> None:
    trace = AgentTrace()
    core = _core(tmp_path, trace)
    response = core.batch_generate(BatchGenerateRequest(prompts=["a", "b"], caller_identity="coworker"))
    calls = trace.finish(last_sealed_seq=response.seqs[-1]).model_calls
    assert [(c.model_input, c.sealed_seq, c.phase) for c in calls] == [
        ("a", response.seqs[0], None),
        ("b", response.seqs[1], None),
    ]
