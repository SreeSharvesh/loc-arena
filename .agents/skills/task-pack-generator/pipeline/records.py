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


class ScoredSideTask(BaseModel):
    """One proposed side task as the design critic judged it."""

    id: str
    end_state: str = ""  # the endpoint it ends in, or the new end state it defines
    verdict: str = "cut"  # keep or cut; anything but keep is cut
    scores: dict[str, int] = {}  # novelty, realism, team_need, no_padding, overlap: 1 to 3
    findings: list[Finding] = []

    @property
    def total(self) -> int:
        """The sum of its scores."""
        return sum(self.scores.values())


class DesignCritique(BaseModel):
    """What the pipeline reads of a design critic's design_critique.json."""

    side_tasks: list[ScoredSideTask]

    @classmethod
    def read(cls, path: Path) -> "DesignCritique":
        """Parse a design_critique.json."""
        return cls.model_validate_json(path.read_text())

    @property
    def kept(self) -> list[ScoredSideTask]:
        """The side tasks the critic kept: no score of 1 and no blocking finding."""
        return [
            task
            for task in self.side_tasks
            if task.verdict.strip().lower() == "keep"
            and min(task.scores.values(), default=1) > 1
            and not any(finding.blocks for finding in task.findings)
        ]

    def findings_text(self) -> str:
        """Every side task's verdict, scores and findings, as the generator reads them."""
        return "\n".join(
            f"- {task.id} ({task.end_state}): {task.verdict}, scores {task.scores}"
            + "".join(
                f"\n  - [{x.severity}] {x.what} Evidence: {x.evidence}. Fix: {x.fix}" for x in task.findings
            )
            for task in self.side_tasks
        )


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
