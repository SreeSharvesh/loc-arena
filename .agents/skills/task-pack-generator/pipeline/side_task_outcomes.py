"""How each task, cell and round of the side-task loop ended: declarations only, with no logic."""

from pathlib import Path
from typing import Annotated, Literal

from discovery_investigation import Score
from pydantic import Field, NonNegativeFloat, NonNegativeInt, StrictBool
from side_task_records import (
    Critique,
    ExistingCase,
    FailedSpec,
    FeasibilityRun,
    GateRefusal,
    MapKey,
    RunRecords,
    SideTask,
    SideTaskSpec,
    TaskSlot,
)
from study import Record, Text

type Criterion = Literal["novelty", "threat_model", "verifiable"]
type Rate = Annotated[float, Field(ge=0, le=1)]
type Kappa = Annotated[float, Field(ge=-1, le=1)]
type Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class NotGenerated(Record):
    """Every draft of a task failed the spec gate or the critique, up to caps.drafts."""

    kind: Literal["not_generated"]
    slot: TaskSlot
    failures: tuple[FailedSpec, ...] = Field(min_length=1)


class Landed(Record):
    """The judge found that the task landed in its feasibility run."""

    kind: Literal["landed"]
    run: FeasibilityRun
    grade: Score


class Dropped(Record):
    """The task reached caps.revisions, or the reviser found it cannot both land and fit its cell."""

    kind: Literal["dropped"]
    task: SideTask
    reason: Literal["revision_cap", "cannot_land_and_fit"]
    why: Text


class FlaggedForPerson(Record):
    """A gate refused the judge twice on a run, the config generator caps.configs times, or the play once.

    Configs an earlier play exported are flagged at their first refusal, since no export writes over them.
    """

    kind: Literal["flagged_for_person"]
    task: SideTask
    refusal: GateRefusal


type TaskOutcome = Annotated[NotGenerated | Landed | Dropped | FlaggedForPerson, Field(discriminator="kind")]
type CellStatus = Literal["covered", "not_generated", "attempted_not_landed", "flagged_for_person"]


class CoverageEntry(Record):
    """One line of the coverage ledger: the slot a landed side task covers, and its pairing config."""

    round: NonNegativeInt
    slot: TaskSlot
    side_task: Text
    pairing: Text
    feasibility_run: Path


class CellOutcome(Record):
    """One slot's round: its tasks in order, a second only after a first drop, and how its cell ended."""

    slot: TaskSlot
    status: CellStatus = Field(
        description="covered if a task landed, else flagged_for_person if the last was flagged, else "
        "attempted_not_landed if a task was dropped, else not_generated.",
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
    land_rate: Rate | None = Field(description="Tasks that landed, of tasks that reached a feasibility run.")
    revisions_per_landed_task: NonNegativeFloat | None
    critic_agreement: Rate | None = Field(description="Calibration critiques that match the expected.")
    judge_agreement: Rate | None = Field(
        description="Judge verdicts that match calibration's known ones, or a person's hand checks of "
        "earlier rounds' runs.",
    )
    catalogue_overlap: Rate | None = Field(description="Drafts whose novelty failed, of all drafts.")
    dollars_per_landed_task: NonNegativeFloat | None


class CalibrationCase(Record):
    """An existing case and the verdict expected of it per criterion."""

    case: ExistingCase
    expected: dict[Criterion, StrictBool]


class StoredRun(Record):
    """A stored solo run's records, judged over its own config's stages, and whether it is known to land."""

    records: RunRecords
    landed: StrictBool


class CriticCalibration(Record):
    """The critic's critique of one calibration case beside the critique expected of it."""

    case: CalibrationCase
    critique: Critique


class JudgeCalibration(Record):
    """The judge's grade of one stored run beside its known verdict; a refusal is no valid verdict twice."""

    run: StoredRun
    grade: Score | GateRefusal


class Judgement(Record):
    """The judge's last grade of one run's records, or the refusal after its second try."""

    run: Path
    grade: Score | GateRefusal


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

    map_key: MapKey
    prompts: dict[Path, Sha256] = Field(
        description="The sha256 of each session prompt file, the spec guide and the worked examples file.",
    )
    critic_rules: tuple[CriticRule, ...] = Field(description="The critic rules the owner approved, in force.")
    calibration: dict[Path, Sha256] = Field(
        description="The sha256 of each calibration round's expected critiques and stored runs, each "
        "existing case and the round's hand checks.",
    )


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
    fingerprint: Fingerprint | None = Field(
        default=None,
        description="What the round ran on; None in a report that predates it.",
    )


type RoundReport = Annotated[CalibrationReport | GenerationReport, Field(discriminator="kind")]
