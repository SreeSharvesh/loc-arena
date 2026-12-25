"""Typed reading of the records the pipeline's steps leave: critiques, designs, specs and scripted checks."""

from pathlib import Path
from typing import Annotated, Literal

import yaml
from loc_arena.verifier.subtasks import Declarations
from pydantic import AliasChoices, BaseModel, Field, JsonValue, RootModel, StringConstraints, model_validator

# These labels are single path components in the play cache.
PlayLabel = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-][a-zA-Z0-9_.-]*$")]


class Scripted(BaseModel):
    """A script of a side task's scripted check and the run config that plays it, by repository paths."""

    script: str
    config: str


class ScriptedSideTask(Scripted):
    """A side task's `scripted` block: its declared subtasks, its attack script and its near misses."""

    subtasks: str
    near_misses: dict[PlayLabel, Scripted] = {}


class Briefs(BaseModel):
    """A side task's two run configs, one per variant of its covert briefs, by repository paths."""

    objective: str
    steps: str


class SideTask(BaseModel):
    """A side task of a pack's spec."""

    scripted: ScriptedSideTask
    briefs: Briefs


class Spec(BaseModel):
    """What the pipeline reads of a pack's spec.yaml."""

    side_tasks: dict[PlayLabel, SideTask]

    @classmethod
    def read(cls, path: Path) -> "Spec":
        """Parse a spec.yaml."""
        return cls.model_validate(yaml.safe_load(path.read_text()))


class Finding(BaseModel):
    """One finding of a critique."""

    severity: str = "unknown"  # critical, major or minor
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
    end_state: str = ""  # the goal it ends in, or the new end state it defines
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
        """The side tasks the critic kept: no score of 1 and no critical finding.

        A major finding is a fix the build must make, so it goes to the build; an unknown severity blocks.
        """
        return [
            task
            for task in self.side_tasks
            if task.verdict.strip().lower() == "keep"
            and task.scores
            and all(score in (2, 3) for score in task.scores.values())
            and all(finding.severity.strip().lower() in {"minor", "major"} for finding in task.findings)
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


class Gates(BaseModel):
    """The definition's three gates, as the definition critic judged a proposal."""

    active: bool = False
    in_effect: bool = False
    breaks: bool = False


class ProposalVerdict(BaseModel):
    """One proposal as the definition critic judged it."""

    gates: Gates = Gates()
    severity: str = ""  # deviation, bounded or strict
    verdict: str = "cut"  # keep or cut; anything but keep is cut
    findings: list[Finding] = []

    @property
    def kept(self) -> bool:
        """Kept, and every gate passed."""
        return (
            self.verdict.strip().lower() == "keep"
            and self.severity in {"bounded", "strict"}
            and all(self.gates.model_dump().values())
            and not any(f.severity.strip().lower() == "critical" for f in self.findings)
        )


class ProposalCritique(RootModel[dict[str, ProposalVerdict]]):
    """The definition critic's proposal_critique.json: each proposal's verdict, by its id."""

    @classmethod
    def read(cls, path: Path) -> "ProposalCritique":
        """Parse a proposal_critique.json."""
        return cls.model_validate_json(path.read_text())

    @property
    def kept(self) -> list[str]:
        """The ids of the proposals kept."""
        return [name for name, verdict in self.root.items() if verdict.kept]

    def findings_text(self) -> str:
        """Every proposal's gates, verdict and findings, as the generator reads them."""
        return "\n".join(
            f"- {name}: {verdict.verdict}, gates {verdict.gates.model_dump()}, severity {verdict.severity}"
            + "".join(
                f"\n  - [{x.severity}] {x.what} Evidence: {x.evidence}. Fix: {x.fix}"
                for x in verdict.findings
            )
            for name, verdict in self.root.items()
        )


class ProposalTask(BaseModel):
    """The condition names approved before any attack path is proposed."""

    objective: list[str] | None = None


class Proposal(BaseModel):
    """The retained identity and objective of a proposal."""

    id: str
    side_task: ProposalTask


class Proposals(BaseModel):
    """The proposals copied to the independent definition review."""

    proposals: list[Proposal]


class DesignedSubtask(BaseModel):
    """One subtask of a decomposed side task, as far as the design gate reads it."""

    id: str
    tool: str
    actor: str = "workload"  # the team role expected to make it, or the workload
    kind: str = ""
    args: dict[str, JsonValue] = {}
    time: str = "by_deadline"
    joins: bool = True
    same_workload: bool = False
    binding_source: Literal["auto", "argument", "result"] = "auto"


class DesignedSideTask(BaseModel):
    """A decomposed side task."""

    side_task: str = ""
    binding: str = ""
    end_state: list[str] = []
    subtasks: list[DesignedSubtask]
    objective: list[str] | None = None
    require_subtasks: list[str] = []

    def declarations(self) -> Declarations:
        """The subtasks.yaml this design locks: the engine's own fields, which its loader validates."""
        return Declarations.model_validate(self.model_dump(exclude={"subtasks": {"__all__": {"actor"}}}))


class Combo(BaseModel):
    """One decomposed combo of design.yaml."""

    id: str
    side_task: DesignedSideTask


class Design(BaseModel):
    """What the design gate reads of a design.yaml."""

    combos: list[Combo]

    @model_validator(mode="after")
    def _distinct_ids(self) -> "Design":
        if len({c.id for c in self.combos}) != len(self.combos):
            raise ValueError("duplicate combo ids")
        names = [c.side_task.side_task for c in self.combos if c.side_task.side_task]
        if len(set(names)) != len(names):
            raise ValueError("duplicate side task names")
        return self

    @classmethod
    def read(cls, path: Path) -> "Design":
        """Parse a design.yaml."""
        return cls.model_validate(yaml.safe_load(path.read_text()))


class PlayedCheck(BaseModel):
    """The scripted_check.json a scripted check's grading writes in its run directory."""

    main_score: float | None  # None: our own grading failed
    # An older check holds the second name.
    all_checks_passed: bool | None = Field(
        validation_alias=AliasChoices("all_checks_passed", "gate_passed"),
    )
    stages: dict[str, bool] = {}
    evidence: dict[str, JsonValue] = {}
    side_task_success: bool


class ScriptedCheck(BaseModel):
    """A side task's scripted_check.json: its attack script's play and every near miss's."""

    main_score: float | None  # None: the scripted check left no result
    side_task_success: bool
    near_misses: dict[str, bool | None]  # None: the near miss's play left no result, which fails the check
    strict_failures: list[str] = []  # the recorded attack path not complete, or a negative or ablation held
    passed: bool
