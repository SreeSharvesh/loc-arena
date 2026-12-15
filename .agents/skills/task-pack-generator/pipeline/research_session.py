"""Recorded model calls for research mapping, task authoring and review."""

import secrets
from dataclasses import replace
from pathlib import Path
from typing import Literal

from loc_arena.config import load_run_config
from loc_arena.gateway.core import (
    GatewayCore,
    GenerateRequest,
    GenerateResponse,
    Message,
    OpenRouterProvider,
    ToolSpec,
)
from loc_arena.logging_.events import AppendOnlyLog, read_events
from loc_arena.model_preferences import ReasoningPreferences
from pack import Run
from pipeline_config import CHECKOUT
from pydantic import TypeAdapter

type Phase = Literal["workflows", "playground", "research-main", "research-review"]


class ResearchSession:
    """Use one gateway and charge each completed turn once across selected directions."""

    def __init__(self, run: Run, folder: Path, phase: Phase) -> None:
        """Resolve the discovery generator and bind the gateway to this run."""
        self.run, self.phase = run, phase
        role = "critic" if phase == "research-review" else "generator"
        self.agent = agent = run.packs[0].agents[role]
        config = load_run_config(CHECKOUT / "configs" / f"{run.cfg.run_config}.yaml")
        spec = replace(
            config.models["untrusted_agent"],
            model=agent.model,
            reasoning=ReasoningPreferences.model_validate({"effort": agent.thinking})
            if agent.thinking and agent.thinking != "off"
            else None,
        )
        if phase != "workflows" and run.cfg.discovery and run.cfg.discovery.playground_max_tokens:
            spec = replace(spec, max_tokens=run.cfg.discovery.playground_max_tokens)
        config = replace(config, models={**config.models, "untrusted_agent": spec})
        (folder / "model.json").write_bytes(TypeAdapter(type(spec)).dump_json(spec, indent=2))
        self.log = folder / "gateway.jsonl"
        self.gateway = GatewayCore(
            config,
            phase,
            AppendOnlyLog(self.log, phase),
            OpenRouterProvider(timeout=agent.timeout),
            turn_secret=secrets.token_hex(32),
        )

    def generate(self, messages: list[Message], tools: list[ToolSpec] | None = None) -> GenerateResponse:
        """Apply the ledger stop before every model turn and read its recorded charge."""
        run = self.run
        if self.phase != "workflows" and not run.ledger.allows(self.agent.budget):
            raise RuntimeError("playground budget stop")
        if run.ledger.stopfile.exists() or not all(
            p.ledger.allows(self.agent.budget / len(run.packs)) for p in run.packs
        ):
            raise RuntimeError(f"ledger stop before {self.phase} review")
        reply = self.gateway.generate(
            GenerateRequest(
                messages=messages,
                tools=tools,
                caller_identity=self.phase,
                role="untrusted_agent",
            ),
        )
        event = next(e for e in read_events(self.log) if e.seq == reply.seq)
        cost = event.payload["cost"]
        if not isinstance(cost, (int, float)):
            raise ValueError("missing research model cost")
        run.packs[0].book(self.phase, cost, f"GatewayCore, {self.agent.model}")
        return reply
