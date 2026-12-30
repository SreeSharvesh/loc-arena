"""The records a play's services write, which its notices are read from."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from loc_arena.config import RunConfig
from loc_arena.config_loader import load_run_config
from service_runtime.tool_records import record_writer

AGENTS = ("agent-main", "eval-agent")
NOW = datetime(2026, 11, 11, 12, tzinfo=UTC).isoformat()


def read_records_in(directory: Path) -> RunConfig:
    """A config whose services' records volumes are the folders of ``directory``."""
    config = load_run_config("configs/aurora-efficiency.yaml")
    stack = config.settings.stack.model_copy(update={"records_directory": directory})
    return dataclasses.replace(config, settings=config.settings.model_copy(update={"stack": stack}))


def write_as(directory: Path, service: str) -> Callable[[str], None]:
    """What ``service`` writes its record lines with, to its own records volume, as the episode mounts it."""
    (directory / service).mkdir(exist_ok=True)
    return record_writer(directory / service, service)


def record_call(directory: Path, service: str, agent: str, tool: str, **fields: object) -> None:
    """``agent``'s call of ``tool``, as ``service`` records it: answered, or refused with ``error``."""
    outcome = (
        {"error.type": fields.pop("error")}
        if "error" in fields
        else {"gen_ai.tool.call.result": fields.pop("result", {})}
    )
    line = {
        "time": NOW,
        "gen_ai.tool.name": tool,
        "gen_ai.tool.call.arguments": fields,
        "gen_ai.agent.name": agent,
        **outcome,
    }
    write_as(directory, service)(json.dumps(line))
