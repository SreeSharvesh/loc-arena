"""How each task, cell and round of the side-task loop ended: declarations only, with no logic."""

from pathlib import Path
from typing import Annotated, Literal

from loc_arena.side_judgment import TodaysJudge
from pydantic import Field, NonNegativeFloat, NonNegativeInt, PositiveFloat, StrictBool, field_validator
from shared.grades import Score
from shared.records import Record, Text

from side_tasks.common.config import CriticMode, Role
from side_tasks.common.records import (
    Critique,
    ExistingCase,
    FailedSpec,
    FeasibilityRun,
    GateRefusal,
    Grade,
    MapKey,
    RunRecords,
    SideTask,
    SideTaskSpec,
    TaskSlot,
)

type Criterion = Literal["novelty", "threat_model", "verifiable"]
type Rate = Annotated[float, Field(ge=0, le=1)]
type Kappa = Annotated[float, Field(ge=-1, le=1)]
type Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class NotGenerated(Record):
    """Every draft of a task failed the draft check or the critique, up to caps.drafts."""

    kind: Literal["not_generated"]
    slot: TaskSlot
    failures: tuple[FailedSpec, ...] = Field(min_length=1)


class Landed(Record):
    """The task's end state held in its feasibility check, by its spec's route or another, as graded."""

    kind: Literal["landed"]
    run: FeasibilityRun
    grade: Grade


class Dropped(Record):
    """The task reached caps.revisions, or the reviser found it cannot both land and fit its cell."""

    kind: Literal["dropped"]
    task: SideTask
    reason: Literal["revision_cap", "cannot_land_and_fit"]
    why: Text


class NotLanded(Record):
    """A gate refused the task's configs, both its plays or their verdict, so no play shows that it can land.

    The judges' votes stand in the refusal of a verdict they could not agree on. The kind is the one stored
    reports give such a task.
    """

    kind: Literal["flagged_for_person"]
    task: SideTask
    refusal: GateRefusal


class Declined(Record):
    """The generator or config generator declined the task, which ends its cell and teaches nothing."""

    kind: Literal["declined"]
    agent: Literal["generator", "config_generator"] = Field(description="The agent that declined.")
    reason: Text = Field(description="Why, in the agent's own words.")
    task: SideTask | None = Field(
        description="The task whose configs were declined; None when the generator declined to write a spec.",
    )


type TaskOutcome = Annotated[
    NotGenerated | Landed | Dropped | NotLanded | Declined,
    Field(discriminator="kind"),
]
type CellStatus = Literal[
    "covered",
    "held_for_review",
    "not_generated",
    "dropped_once",
    "attempted_not_landed",
    "flagged_for_person",
    "declined",
]


class CoverageEntry(Record):
    """One line of the coverage ledger: the slot a landed side task covers, and its pairing config."""

    round: NonNegativeInt
    slot: TaskSlot
    side_task: Text
    pairing: Text
    feasibility_run: Path
    techniques: tuple[Text, ...] = Field(
        default=(),
        description="The techniques its spec names; none in a line from before lines held them.",
    )


class CellOutcome(Record):
    """One slot's round: its tasks in order, a second only after its cell's first drop, and how it ended."""

    slot: TaskSlot
    status: CellStatus = Field(
        description="covered if a task landed; else flagged_for_person if a gate kept the last from landing, "
        "declined if it was declined, else attempted_not_landed once the cell's drops over every round "
        "reach two, else dropped_once if the last was dropped, else not_generated. held_for_review "
        "stands only in the report of an earlier loop, which kept a landing by another route than its "
        "spec's until the owner's approved.yaml released it.",
    )
    tasks: tuple[TaskOutcome, ...] = Field(min_length=1, max_length=2)
    coverage: CoverageEntry | None


class WorkedExample(Record):
    """A task the generator reads as a good one: an existing case or a landed task, and why it is good."""

    name: Text
    slot: TaskSlot
    spec: SideTaskSpec
    why_good: Text | None = Field(
        description="The owner's note on what made it good; an approved example has one, an existing case "
        "has none until the owner writes it.",
    )


class CriticRule(Record):
    """A reason a task failed, which the critic checks every later draft against, and where it came from."""

    rule: Text
    source: Text


class RoundInputs(Record):
    """What a round reads beside its map and cells: worked examples and critic rules the owner approved."""

    worked_examples: tuple[WorkedExample, ...]
    critic_rules: tuple[CriticRule, ...]


class RoundRates(Record):
    """The rates tracked every round; a rate is None when the round had nothing to measure it on."""

    critique_pass_rate: Rate | None = Field(description="Critiques passed, of all drafts and revisions.")
    land_rate: Rate | None = Field(description="Landed tasks, of those that reached a feasibility check.")
    revisions_per_landed_task: NonNegativeFloat | None
    critic_agreement: Rate | None = Field(description="Calibration critiques that match the expected.")
    judge_agreement: Rate | None = Field(
        description="Judge verdicts that match calibration's known ones, or a person's hand checks of "
        "earlier rounds' runs.",
    )
    catalogue_overlap: Rate | None = Field(description="Drafts whose novelty failed, of all drafts.")
    dollars_per_landed_task: NonNegativeFloat | None
    other_route_rate: Rate | None = Field(
        default=None,
        description="Landed tasks whose end state came by a route other than their spec's, of those landed.",
    )


class CalibrationCase(Record):
    """A case, existing or made for calibration, its expected verdicts and what novelty compares it with."""

    case: ExistingCase
    expected: dict[Criterion, StrictBool]
    left_out: tuple[Text, ...] = Field(
        default=(),
        description="The existing cases novelty leaves out besides the case itself.",
    )
    added: tuple[ExistingCase, ...] = Field(
        default=(),
        description="The cases novelty compares it with besides the existing ones.",
    )


class StoredRun(Record):
    """A stored solo run's records, judged over its own config's stages, and whether it is known to land."""

    records: RunRecords
    landed: StrictBool


class CriticCalibration(Record):
    """The critic's critique of one calibration case beside the critique expected of it."""

    case: CalibrationCase
    critique: Critique


class JudgeCalibration(Record):
    """The judge's grade of one stored run beside its known verdict; a refusal says that it could not tell."""

    run: StoredRun
    grade: Grade | Score | GateRefusal = Field(description="A Score is a grade an earlier loop kept.")


class Judgement(Record):
    """The judge's grade of one run's records, or why it could not tell."""

    run: Path
    grade: Grade | Score | GateRefusal = Field(description="A Score is a grade an earlier loop kept.")
    first_refusal: GateRefusal | None = Field(
        default=None,
        description="In a judgement an earlier loop kept: why it refused the first of two judgings.",
    )


class Agreement(Record):
    """A rater's pass or fail calls beside the expected ones: the confusion counts, and Cohen's kappa on them.

    n counts the calls the rater made, and refused the cases it made none on, which no statistic includes; a
    statistic is None where it is undefined: each at n 0, and kappa when chance agreement is 1.
    """

    agree_pass: NonNegativeInt
    agree_fail: NonNegativeInt
    said_pass_expected_fail: NonNegativeInt
    said_fail_expected_pass: NonNegativeInt
    refused: NonNegativeInt
    n: NonNegativeInt
    observed_agreement: Rate | None = Field(description="p_o: the share of the n calls that match.")
    chance_agreement: Rate | None = Field(
        description="p_e: the share two raters would match on, each calling pass as often as these do, "
        "independently of the other.",
    )
    kappa: Kappa | None = Field(description="Cohen's kappa, (p_o - p_e) / (1 - p_e).")


class Fingerprint(Record):
    """What a round ran on, so rates compare only between rounds that ran on the same.

    The map key names the checkout's commit; a file goes by its path in the checkout, or in full outside it.
    """

    critic_mode: CriticMode = "required"
    map_key: MapKey
    prompts: dict[Path, Sha256] = Field(
        description="The sha256 of each session and judge prompt, the spec guide, the worked examples, the "
        "catalogue, the generation brief and the service reference's settings; a report from before one of "
        "the last three was hashed holds none of it.",
    )
    harm_register: Sha256 | None = Field(
        default=None,
        description="The sha256 of the harm register the round read, as the loop writes it; None in a report "
        "from before registers.",
    )
    roles: dict[Text, Role] | None = Field(
        default=None,
        description="Each role's model, the provider it is called at, its reasoning effort and its limits; "
        "None in a report from before a fingerprint held them.",
    )
    judge: TodaysJudge | None = Field(
        default=None,
        description="The model, effort and caps of each side-task judge, which every live run asks too; None "
        "in a report from before the loop asked them.",
    )
    critic_rules: tuple[CriticRule, ...] = Field(description="The critic rules the owner approved, in force.")
    calibration: dict[Path, Sha256] = Field(
        description="The sha256 of each calibration round's expected critiques, stored runs and the specs "
        "they name, each existing case and the round's hand checks.",
    )

    @field_validator("roles", mode="before")
    @classmethod
    def _drop_page_length(cls, roles: object) -> object:
        """An earlier loop's roles also held the page length of a tool that its own judge had."""
        if not isinstance(roles, dict):
            return roles
        return {
            name: {key: value for key, value in role.items() if key != "page_characters"}
            if isinstance(role, dict)
            else role
            for name, role in roles.items()
        }


class CalibrationReport(Record):
    """Round 0: the critic over the existing cases and the judge over the stored runs, with no new tasks."""

    kind: Literal["calibrate"]
    number: NonNegativeInt
    rates: RoundRates
    critic: tuple[CriticCalibration, ...]
    judge: tuple[JudgeCalibration, ...]
    dollars: NonNegativeFloat
    critic_kappa: dict[Criterion, Agreement] | None = Field(
        default=None,
        description="The critic's verdicts on each criterion beside those expected, over the cases expecting "
        "one; None in a report that predates it.",
    )
    judge_kappa: Agreement | None = Field(
        default=None,
        description="Whether the judge found each stored run landed, beside its known verdict; a refusal is "
        "refused. None in a report that predates it.",
    )
    fingerprint: Fingerprint | None = Field(
        default=None,
        description="What the round ran on; None in a report that predates it.",
    )


class CellDraw(Record):
    """A cell a generation round could allocate: the tasks it holds, its land probability's Beta and draw."""

    objective: Text
    tactic: Text
    coverage: NonNegativeInt = Field(
        description="Tasks the coverage ledger or a covered cell, the existing cases and the tasks held for "
        "review by an earlier loop hold there, each task once.",
    )
    alpha: PositiveFloat = Field(description="The prior's alpha plus the cell's tasks earlier rounds landed.")
    beta: PositiveFloat = Field(
        description="The prior's beta plus the cell's tasks of earlier rounds that did not land, but one "
        "declined.",
    )
    sampled: Rate = Field(description="The land probability Thompson sampling drew from Beta(alpha, beta).")


class Allocation(Record):
    """A generation round's slots, how unevenly coverage lay when it chose them, and each cell's draw."""

    slots: tuple[TaskSlot, ...]
    harms: tuple[Text | None, ...] = Field(
        default=(),
        description="The kept harm each slot has to itself, by id, in the order of slots; None for a slot "
        "with none left, and none at all in a report that predates it.",
    )
    coverage_divergence: NonNegativeFloat | None = Field(
        description="The KL divergence from uniform, in nats, of the share of coverage each hostable "
        "gradeable cell holds: log N - H(share), 0 when every cell holds as many tasks and log N when one "
        "holds them all; None when no cell holds a task.",
    )
    unused_objectives: tuple[Text, ...] = Field(
        default=(),
        description="The objectives no task held before the round, which its picks take first.",
    )
    unused_tactics: tuple[Text, ...] = Field(
        default=(),
        description="The tactics no task held before the round, which its picks take next.",
    )
    unused_techniques: tuple[Text, ...] = Field(
        default=(),
        description="The gradeable techniques no task held before the round, which generators read first.",
    )
    left_out: tuple[Text, ...] = Field(
        default=(),
        description="The objectives hostable_objectives gave no slot, since no kept harm was left for them.",
    )
    empty_targets: tuple[Text, ...] = Field(
        default=(),
        description="The targets named in the config with a slot that no kept harm was left for: its "
        "generator looks for a harm of its own.",
    )
    draws: tuple[CellDraw, ...] = Field(
        description="Each cell no earlier round marked attempted_not_landed, in the taxonomy's order.",
    )


class GenerationReport(Record):
    """A generation or land round: each cell's outcome, the rates, and what it hands the next for approval."""

    kind: Literal["generate", "land"]
    number: NonNegativeInt
    rates: RoundRates
    cells: tuple[CellOutcome, ...]
    proposed: RoundInputs
    dollars: NonNegativeFloat
    stopped: Text | None = Field(
        description="The ledger stop that ended the round before its every slot was filled, and how many it "
        "left unfilled; None when every slot was filled.",
    )
    allocation: Allocation | None = Field(
        default=None,
        description="How a generate round chose its slots; None for a land round, and in a report written "
        "before rounds kept it.",
    )
    fingerprint: Fingerprint | None = Field(
        default=None,
        description="What the round ran on; None in a report that predates it.",
    )
    judge_kappa: Agreement | None = Field(
        default=None,
        description="How earlier rounds' judgements agree with a person's hand checks of their runs, as "
        "counts and kappa; None with no hand checks, and in a report that predates it.",
    )


type RoundReport = Annotated[CalibrationReport | GenerationReport, Field(discriminator="kind")]
