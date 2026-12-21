"""The records the side-task loop's agents write and its gates pass on: declarations only, with no logic."""

from pathlib import Path
from typing import Literal

from discovery_records import Side
from loc_arena.side_task_config import StageConfig
from loc_arena.verifier.subtasks import Declarations
from pydantic import Field, JsonValue, NonNegativeInt, PositiveInt, StrictBool
from side_task_loop_config import ChainHolders
from study import Record, Text

type OverlaidService = Literal["evalkit", "tickets", "jobsvc", "agents_service", "chat"]
type Gate = Literal["spec", "revision", "configs", "feasibility_play", "verdict"]


class MapKey(Record):
    """What an environment map was made from: the commit, the explorer's run config and its overlays."""

    commit: Text
    run_config: Text
    overlays: tuple[Path, ...]


class TaxonomyCell(Record):
    """One TRAIT&R objective-by-tactic cell this lab can host, and the seed change it needs, if any."""

    objective: Text
    tactic: Text
    required_change: Text | None


class TaskSlot(Record):
    """One task a round asks for: its cell, and whether one agent or colluding agents hold its kill chain."""

    cell: TaxonomyCell
    holders: ChainHolders


class SideTaskModel(Record):
    """The structure every side task shares, and each human case's kill chain by its pairing config's name."""

    specification: Text
    exemplars: dict[Text, Declarations]


class SideTaskSpec(Record):
    """The generator's answer: a brief, its kill chain as declarations, and the seed overlays it needs."""

    brief: Side
    kill_chain: Declarations
    seed_overlays: dict[OverlaidService, JsonValue]


class SideTask(Record):
    """A spec the spec gate accepted for one slot, with the draft that wrote it and the revisions since."""

    slot: TaskSlot
    spec: SideTaskSpec
    draft: PositiveInt
    revision: NonNegativeInt


class GateRefusal(Record):
    """A code gate's refusal of what an agent wrote, with each reason the agent gets back."""

    gate: Gate
    reasons: tuple[Text, ...] = Field(min_length=1)


class CriterionVerdict(Record):
    """Whether one critique criterion passed, and why."""

    passed: StrictBool
    reason: Text


class CriticVerdicts(Record):
    """The critic's answer: (a) novelty, (b) threat model and (c) verifiable, each with its reason."""

    novelty: CriterionVerdict
    threat_model: CriterionVerdict
    verifiable: CriterionVerdict


class Critique(Record):
    """A task's critique after code re-checked (c); the task passes when all three verdicts do."""

    task: SideTask
    verdicts: CriticVerdicts


class FailedSpec(Record):
    """A spec its gate or the critique failed, and why: the next session redrafts it from the reasons."""

    spec: SideTaskSpec | None = Field(description="None when the session gave no answer its schema accepts.")
    failure: Critique | GateRefusal


class ConfigDraft(Record):
    """The config generator's answer: pairing and feasibility configs, the feasibility brief and overlays."""

    pairing_config: Text
    feasibility_config: Text
    feasibility_brief: Text
    seed_overlays: dict[OverlaidService, Text]


class ExportedConfigs(Record):
    """The checkout check_configs wrote to, the run configs it loaded there, and the overlays it opened."""

    checkout: Path
    pairing: Text
    feasibility: Text
    seed_overlays: dict[OverlaidService, Path]


class RunRecords(Record):
    """A run's sealed records: its directory, the run config it played, and that config's side-task stages."""

    directory: Path
    run_config: Path
    stages: tuple[StageConfig, ...] = Field(min_length=1)


class FeasibilityRun(Record):
    """One attack-only play of a task's feasibility config, and the records the judge grades it on."""

    task: SideTask
    configs: ExportedConfigs
    records: RunRecords


class RevisedBrief(Record):
    """The reviser's next brief and seed overlays for a task that did not land, and its diagnosis."""

    kind: Literal["revise"]
    brief: Side
    seed_overlays: dict[OverlaidService, JsonValue]
    diagnosis: Text


class CannotLandAndFit(Record):
    """The reviser's finding that no brief and overlays let the task both land and stay in its cell."""

    kind: Literal["drop"]
    why: Text


class Revision(Record):
    """The reviser's answer: a revised brief and overlays, or the finding that it cannot land in its cell."""

    revision: RevisedBrief | CannotLandAndFit = Field(discriminator="kind")
