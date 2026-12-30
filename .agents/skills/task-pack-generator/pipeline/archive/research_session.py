"""Recorded model calls for research mapping, task authoring and review."""

from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Literal

from loc_arena.config_loader import load_run_config
from loc_arena.gateway.core import (
    GatewayCore,
    GenerateRequest,
    GenerateResponse,
    Message,
    OpenRouterProvider,
    ToolSpec,
    has_recorded_response,
    matches_input,
    output_fingerprint,
)
from loc_arena.logging_.events import AppendOnlyLog, read_events
from loc_arena.model_preferences import ReasoningPreferences
from loc_arena.tasks.evidence_reader import StageTurn, pi_reader
from pydantic import TypeAdapter
from shared.paths import CHECKOUT

from archive.pack import Pack, Run
from archive.study_agent import study_session

type Phase = Literal["workflows", "playground", "research-main", "research-review"]


@contextmanager
def reserve_shared(run: Run, phase: str, budget: float) -> Generator[None]:
    """Reserve each direction's share against the same ledger that will pay it."""
    packs = run.packs if run.cfg.discovery else run.packs[:1]
    with ExitStack() as charges:
        for pack in packs:
            charges.enter_context(pack.reserve(phase, budget / len(packs)))
        yield


def read_checkout(pack: Pack, phase: str, text: str, folder: Path) -> None:
    """Let Pi inspect only the filtered checkout, with the host gateway recording every turn."""
    config = load_run_config(CHECKOUT / "configs/meridian_control.explorer.yaml")
    agent = pack.agents["generator"]
    provider = OpenRouterProvider(
        timeout=agent.timeout,
        outage_seconds=config.settings.gateway.outage_seconds,
    )
    with (
        reserve_shared(pack.run, phase, agent.budget)
        if phase == "environment"
        else pack.reserve(phase, agent.budget),
        pi_reader(
            folder,
            config.settings,
            pack.run.main,
            checkout=True,
        ) as process,
    ):
        cost, failure = study_session(
            process,
            config,
            agent,
            provider,
            phase,
            text,
            folder,
            response=folder / "response.txt",
        )
        pack.book(phase, cost, f"GatewayCore, {agent.model}")
        if failure:
            raise RuntimeError(failure)


class ResearchSession:
    """Use one gateway and charge each completed turn once across selected directions."""

    def __init__(
        self,
        run: Run,
        folder: Path,
        phase: str,
        *,
        pack: Pack | None = None,
        role: str | None = None,
    ) -> None:
        """Resolve the discovery generator and bind the gateway to this run."""
        self.run, self.phase = run, phase
        self.pack = pack
        role = role or ("critic" if phase == "research-review" else "generator")
        self.agent = agent = (pack or run.packs[0]).agents[role]
        config = run.team
        spec = replace(
            config.models["untrusted_agent"],
            model=agent.model,
            reasoning=ReasoningPreferences.model_validate({"effort": agent.thinking})
            if agent.thinking and agent.thinking != "off"
            else None,
        )
        if phase == "playground" and run.cfg.discovery and run.cfg.discovery.playground_max_tokens:
            spec = replace(spec, max_tokens=run.cfg.discovery.playground_max_tokens)
        config = replace(config, models={**config.models, "untrusted_agent": spec})
        model = folder / "model.json"
        encoded = TypeAdapter(type(spec)).dump_json(spec, indent=2)
        if model.exists():
            if model.read_bytes() != encoded:
                raise ValueError("recorded research model settings changed")
        else:
            model.write_bytes(encoded)
        self.log = folder / "gateway.jsonl"
        self.folder = folder
        self.events = AppendOnlyLog(self.log, phase)
        self.gateway = GatewayCore(
            config,
            phase,
            self.events,
            OpenRouterProvider(
                timeout=agent.timeout,
                outage_seconds=config.settings.gateway.outage_seconds,
            ),
        )

    def generate(
        self,
        messages: list[Message],
        tools: list[ToolSpec] | None = None,
        *,
        before_seal: StageTurn | None = None,
    ) -> GenerateResponse:
        """Apply the ledger stop before every model turn and read its recorded charge."""
        run = self.run
        if self.pack:
            with self.pack.reserve(self.phase, self.agent.budget):
                return self._complete(self.pack, messages, tools, before_seal)
        with reserve_shared(run, self.phase, self.agent.budget):
            return self._complete(run.packs[0], messages, tools, before_seal)

    def _complete(
        self,
        pack: Pack,
        messages: list[Message],
        tools: list[ToolSpec] | None,
        before_seal: StageTurn | None,
    ) -> GenerateResponse:
        request = GenerateRequest(
            messages=messages,
            tools=tools,
            caller_identity=self.phase,
            role="untrusted_agent",
        )
        settings = self.run.cfg.discovery
        if settings and settings.reuse_from and (self.phase == "main" or self.phase.startswith("sidem")):
            previous = CHECKOUT / settings.reuse_from.expanduser()
            source = previous / "packs" / pack.name / "study" / self.phase
            if (source / "gateway.jsonl").exists():
                return self._reuse_proposal(pack, source, request)
            if self.phase == "main":
                raise ValueError("no recorded main proposals for this direction")
        seq = self.events.next_seq()
        saved = False
        try:
            response = self.gateway.generate(request, before_seal=before_seal)
            saved = True
            return response
        finally:
            # A paid response can fail to reach disk. Its charge still belongs in this budget.
            if self.events.next_seq() > seq:
                event = next(e for e in read_events(self.log) if e.seq == seq)
                if event.result != {"provider_failed": True}:
                    cost = event.payload["cost"]
                    if isinstance(cost, (int, float)):
                        pack.book(self.phase, cost, f"GatewayCore, {self.agent.model}")
                    elif saved:
                        raise ValueError("missing research model cost")

    def _reuse_proposal(self, pack: Pack, source: Path, request: GenerateRequest) -> GenerateResponse:
        """Reuse a completed proposal only if its exact request and answer match the recorded call."""
        record = source / "gateway.jsonl"
        (event,) = read_events(record)
        text = (source / "response.txt").read_text(encoding="utf-8")
        cost = event.payload.get("cost")
        if (
            not has_recorded_response(event, self.phase)
            or event.payload.get("model_role") != request.role
            or not matches_input(request, event)
            or event.payload.get("output_fp") != output_fingerprint(request, text, None)
            or (source / "model.json").read_bytes() != (self.folder / "model.json").read_bytes()
            or not isinstance(cost, (int, float))
            or cost < 0
        ):
            raise ValueError(f"recorded proposal does not match {self.phase}")
        self.log.write_bytes(record.read_bytes())
        pack.book(self.phase, cost, f"carried forward from {record}")
        pack.log(f"reused {self.phase}, carried forward ${cost:.4f}")
        return GenerateResponse(text=text, seq=event.seq)
