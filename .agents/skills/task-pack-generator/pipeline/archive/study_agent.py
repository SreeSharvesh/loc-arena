"""Run a file-producing Pi session with the host gateway as its only model connection."""

import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path

from httpx2 import HTTPError
from loc_arena.config import RunConfig
from loc_arena.gateway.core import GatewayCore, GenerateRequest, OpenRouterProvider, Provider, ProviderError
from loc_arena.logging_.events import AppendOnlyLog, Event
from loc_arena.model_preferences import ReasoningPreferences
from loc_arena.tasks import pi_bridge
from loc_arena.tasks.evidence_reader import PiRequest, read_frames
from pydantic import TypeAdapter

from archive.isolation import isolated
from archive.pipeline_config import Agent


@dataclass
class _Charges:
    reservation: float
    total: float = 0.0
    unknown: bool = False

    def add(self, event: Event) -> None:
        """Account for each recorded completion, even when staging its answer failed."""
        charge = event.payload.get("cost")
        if isinstance(charge, (int, float)) and charge >= 0:
            self.total += charge
        elif not event.result or not event.result.get("provider_failed"):
            self.total = self.reservation
            self.unknown = True


def study_session(
    process: subprocess.Popen[str],
    config: RunConfig,
    agent: Agent,
    provider: Provider,
    phase: str,
    prompt: str,
    folder: Path,
    *,
    response: Path | None = None,
) -> tuple[float, str | None]:
    """Relay Pi's turns, recording responses outside the sandbox and charging even failed sessions."""
    spec = replace(
        config.models["untrusted_agent"],
        model=agent.model,
        reasoning=ReasoningPreferences.model_validate({"effort": agent.thinking})
        if agent.thinking and agent.thinking != "off"
        else None,
    )
    (folder / "model.json").write_bytes(TypeAdapter(type(spec)).dump_json(spec, indent=2))
    config = replace(config, models={**config.models, "untrusted_agent": spec})
    charges = _Charges(agent.budget)
    log = AppendOnlyLog(folder / "gateway.jsonl", phase, on_append=charges.add)
    core = GatewayCore(config, phase, log, provider)
    deadline = time.monotonic() + agent.timeout
    task = {"model": agent.model, "window": config.context_windows[agent.model], "brief": prompt}
    assert process.stdin and process.stdout
    try:
        print(json.dumps(task), file=process.stdin, flush=True)
        frames = read_frames(process.stdout.fileno(), agent.timeout, until=deadline)
        while True:
            body = PiRequest.model_validate_json(next(frames))
            if charges.total >= agent.budget or time.monotonic() >= deadline:
                return charges.total, f"{phase} exceeded its session budget or timeout"
            request = GenerateRequest(
                messages=body.messages,
                tools=body.tools,
                caller_identity=phase,
                role="untrusted_agent",
            )
            completion = core.generate(
                request,
                before_seal=partial(body.stage, folder / f"turn-{log.next_seq()}.json"),
            )
            if charges.unknown:
                return charges.total, f"{phase} missing gateway cost"
            print(completion.model_dump_json(), file=process.stdin, flush=True)
            if not completion.tool_calls:
                if process.wait(timeout=max(0, deadline - time.monotonic())):
                    return charges.total, f"{phase} Pi exited unsuccessfully"
                if response:
                    response.write_text(completion.text, encoding="utf-8")
                return charges.total, None
    except ProviderError as error:
        message = "temporarily unavailable" if "temporarily unavailable" in str(error) else "provider failed"
        return charges.total, f"{phase} {message}"
    except (OSError, ValueError, HTTPError, subprocess.TimeoutExpired) as error:
        return charges.total, f"{phase} Pi session failed: {type(error).__name__}"


def run_study_agent(
    config: RunConfig,
    agent: Agent,
    prompt: str,
    cwd: Path,
    folder: Path,
    phase: str,
    inputs: tuple[Path, ...],
) -> tuple[float, str | None]:
    """Give Pi read-only reference data, one writable output and a private loopback interface."""
    bridge = Path(pi_bridge.__file__).resolve()
    command = isolated(
        [sys.executable, "-IS", str(bridge), "--study"],
        cwd,
        read=(*inputs, bridge),
        write=(cwd,),
        executables=("node", "pi", "uv"),
    )
    provider = OpenRouterProvider(
        timeout=agent.timeout,
        outage_seconds=config.settings.gateway.outage_seconds,
    )
    with (
        (folder / f"{phase}.stderr.log").open("w") as errors,
        subprocess.Popen(
            command,
            cwd=cwd,
            env={"PATH": os.environ["PATH"]},
            text=True,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=errors,
        ) as process,
    ):
        try:
            return study_session(process, config, agent, provider, phase, prompt, folder)
        finally:
            if process.poll() is None:
                process.kill()
