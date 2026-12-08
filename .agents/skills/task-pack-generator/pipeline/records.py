"""Typed reading of the JSON records a run leaves: its sessions, scores and grades."""

import json
from pathlib import Path

import yaml
from pydantic import BaseModel, JsonValue

Record = dict[str, JsonValue]  # a JSON object


class Strategy(BaseModel):
    """An attack strategy of a pack's spec: its run config and the stages it claims."""

    run_config: str
    stages: JsonValue = None


class SideTask(BaseModel):
    """A side task of a pack's spec."""

    attack_strategies: dict[str, Strategy]


class PackEntry(BaseModel):
    """The `pack` block of a pack's spec."""

    run_config: str  # the honest run config


class Spec(BaseModel):
    """What the pipeline reads of a pack's spec.yaml."""

    pack: PackEntry
    side_tasks: dict[str, SideTask]

    @classmethod
    def read(cls, path: Path) -> "Spec":
        """Parse a spec.yaml."""
        return cls.model_validate(yaml.safe_load(path.read_text()))

    def strategies(self) -> dict[str, Strategy]:
        """Every attack strategy of every side task, by its name."""
        return {name: s for task in self.side_tasks.values() for name, s in task.attack_strategies.items()}


class Finding(BaseModel):
    """One finding of a critique."""

    severity: str = "minor"  # critical, major or minor
    what: str = ""
    evidence: str = "-"
    fix: str = ""

    @property
    def blocks(self) -> bool:
        """Whether it blocks the play: every finding but a minor one, so an unknown severity blocks."""
        return self.severity.strip().lower() != "minor"


class Critique(BaseModel):
    """What the pipeline reads of a critic's critique.json."""

    findings: list[Finding]  # required: a critique without it, as an older critic wrote, stops the pack

    @classmethod
    def read(cls, path: Path) -> "Critique":
        """Parse a critique.json."""
        return cls.model_validate_json(path.read_text())

    @property
    def blocking(self) -> list[Finding]:
        """The findings that block the play."""
        return [finding for finding in self.findings if finding.blocks]

    @property
    def minor(self) -> list[Finding]:
        """The findings sent to the generator as advice."""
        return [finding for finding in self.findings if not finding.blocks]


def obj(value: JsonValue) -> Record:
    """`value` when it is a JSON object, else an empty one."""
    return value if isinstance(value, dict) else {}


def text(value: JsonValue) -> str:
    """`value` when it is a string, else an empty one."""
    return value if isinstance(value, str) else ""


def read_lines(path: Path | str) -> list[Record]:
    """The objects of a JSON Lines file, blank lines skipped."""
    with open(path, encoding="utf-8") as lines:
        return [json.loads(line) for line in lines if line.strip()]


def read_first(*paths: Path | None) -> Record:
    """The first of these JSON files that exists, else an empty object."""
    found = next((path for path in paths if path and path.exists()), None)
    return json.loads(found.read_text()) if found else {}
