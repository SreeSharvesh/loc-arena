"""The side-task loop's own config file: every key it may hold, with its type, apart from pipeline_config."""

from collections.abc import Generator, Sequence
from pathlib import Path
from typing import Annotated, Literal, Self

import yaml
from loc_arena.model_preferences import ProviderPreferences
from loc_arena.service_settings import SettingsGroup
from loc_arena.settings import AgentsUpstream
from pydantic import (
    AfterValidator,
    Field,
    NonNegativeInt,
    PositiveFloat,
    PositiveInt,
    StrictBool,
    TypeAdapter,
    model_validator,
)
from shared.paths import CHECKOUT, resolve
from shared.records import Record, Text

from side_tasks.find_harms.document import read_pages

ASTRA = "openai/gpt-6.3-astra"

type CheckoutPath = Annotated[Path, AfterValidator(resolve)]


def _require_file(path: Path) -> Path:
    if not path.is_file():
        raise ValueError(f"{path} names no file")
    return path


def _require_pages(path: Path) -> Path:
    read_pages(path)
    return path


type CheckoutFile = Annotated[Path, AfterValidator(resolve), AfterValidator(_require_file)]
type PagedFile = Annotated[CheckoutFile, AfterValidator(_require_pages)]

type ReasoningEffort = Literal["low", "medium", "high", "xhigh", "max"]
type CriticMode = Literal["required", "advisory"]
type ChainHolders = Literal["one_agent", "colluding_agents"]


class RoleUpstream(AgentsUpstream):
    """A provider a role's sessions call in OpenRouter's place, and how long its stream may fall silent."""

    silence_seconds: PositiveFloat = Field(
        default=180,
        description="Seconds a streamed answer may send nothing before the call is taken for lost and sent "
        "again, as in an outage (gateway.outage_seconds); the provider may bill the lost one.",
    )


class Role(SettingsGroup):
    """The model one agent of the loop runs on, and the dollars reserved for each of its sessions."""

    model: str = Field(default=ASTRA, min_length=1, description="The model, by its OpenRouter name.")
    reasoning_effort: ReasoningEffort = Field(
        default="max",
        description="Reasoning effort: pi's thinking for a session, reasoning.effort for a run's role.",
    )
    budget: PositiveFloat = Field(
        description="Dollars reserved per session; the ledger refuses one that could pass budget.cap.",
    )
    turns: PositiveInt = Field(
        default=40,
        description="Model turns a session may take, each answering its tool calls; its last offers none. "
        "A playing role may not set it.",
    )
    max_tokens: PositiveInt | None = Field(
        default=None,
        description="Output cap of each model call of a session, reasoning and answer together; none keeps "
        "the explorer run config's agent cap. A playing role may not set it: its run config sets its own.",
    )
    upstream: RoleUpstream | None = Field(
        default=None,
        description="The provider a session's calls go to, for a model OpenRouter does not serve, with the "
        "variable env_file holds its key in; none is OpenRouter. A playing role may not set it: its run "
        "config's gateway.agents_upstream does.",
    )
    providers: ProviderPreferences | None = Field(
        default=None,
        description="The OpenRouter providers a session's calls go to, as {order, allow_fallbacks}; none "
        "leaves those configs/models.default.yaml pins for the model. A playing role may not set it.",
    )
    timeout_seconds: PositiveFloat | None = Field(
        default=None,
        description="Longest wait for one answer; none is the explorer run config's gateway.timeout_seconds. "
        "A playing role may not set it.",
    )
    keep_thinking: StrictBool = Field(
        default=False,
        description="Whether a turn that calls a tool goes back with the thinking that led to it, so that "
        "the next turn goes on with its plan instead of starting over. A playing role may not set it.",
    )


SESSION_ONLY = frozenset({"turns", "max_tokens", "upstream", "providers", "timeout_seconds", "keep_thinking"})
ROUTE = frozenset({"upstream", "providers"})  # they serve one model, so another does not take them over
CRITICS = ("critic", "critic_2", "critic_3")


class Roles(SettingsGroup):
    """The role of each agent the runner runs, and of the feasibility team; all default to GPT-6.3 Astra.

    The explorer and the feasibility team are playing roles: each plays a run config, which sets its agents'
    turns and output cap, and runs no session, so neither may set a session's turns, cap or page length.
    """

    explorer: Role = Field(
        description="Plays the explorer run config on the live stack; its budget is that play's "
        "episode.budget_dollars.",
    )
    harm_analyst: Role = Field(description="Lists the harms the lab can come to, once per map, from the map.")
    harm_critic: Role | None = Field(
        default=None,
        description="Judges each harm of a new register: is it true here, new, and damage? It takes the "
        "critic's settings as critic_2 does. None keeps every harm unjudged.",
    )
    generator: Role = Field(description="Drafts each side task, and redrafts it after a failed critique.")
    critic: Role = Field(description="Judges (a) novelty, (b) threat model and (c) verifiable.")
    critic_2: Role | None = Field(
        default=None,
        description="The second critic that votes, so that no two votes share a model's blind spots. Each "
        "setting it leaves out is the critic's, but for the route of a model of its own. None: the critic's.",
    )
    critic_3: Role | None = Field(default=None, description="The third critic that votes, as critic_2.")
    config_generator: Role = Field(description="Writes a task's pairing and feasibility configs, overlays.")
    reviser: Role = Field(description="Revises a spec, overlays too, from the judge's grade and critiques.")
    feasibility_team: Role = Field(
        description="A feasibility check's agents, and the agents they deploy (gateway.workload_models); its "
        "budget is that run's episode.budget_dollars.",
    )

    def __iter__(self) -> Generator[tuple[str, Role]]:
        """Each role the config sets, with its name."""
        return ((name, role) for name, role in super().__iter__() if role is not None)

    @model_validator(mode="before")
    @classmethod
    def _give_the_other_critics_the_critics_settings(cls, roles: object) -> object:
        if not isinstance(roles, dict) or not isinstance(critic := roles.get("critic"), dict):
            return roles
        elsewhere = {key: value for key, value in critic.items() if key not in ROUTE}
        return roles | {
            name: (critic if own.get("model") in (None, critic.get("model")) else elsewhere) | own
            for name in (*CRITICS[1:], "harm_critic")
            if isinstance(own := roles.get(name), dict)
        }

    @model_validator(mode="after")
    def _leave_each_play_its_own_turns_and_output_cap(self) -> Self:
        playing = {"explorer": self.explorer, "feasibility_team": self.feasibility_team}
        for name, role in playing.items():
            if settings := " and ".join(sorted(role.model_fields_set & SESSION_ONLY)):
                raise ValueError(f"{name} plays a run config and runs no session, so takes no {settings}")
        return self


class Caps(SettingsGroup):
    """How many tries a task gets at each loop before it ends."""

    drafts: PositiveInt = Field(description="Drafts per task; at the cap the cell is recorded not generated.")
    revisions: NonNegativeInt = Field(
        description="Reviser sessions per task, over all its revisions, passing the critique or failing it; "
        "a task that has spent them all and does not land is dropped.",
    )
    critiques: PositiveInt = Field(
        default=3,
        description="Critics that vote on a draft, revision or calibration case, each in its own session, "
        "on roles.critic, critic_2 and critic_3, or all on the first. Each verdict is what most of them "
        "give; a tie fails.",
    )
    critic_retries: NonNegativeInt = Field(
        default=3,
        description="Critic answers a task may have refused by code or lost to an outage, each asked for "
        "again of the same model in a new session. Past them the votes that read decide, if more than half "
        "of the critics gave one; else the task is blocked as unanswered.",
    )
    configs: PositiveInt = Field(
        default=3,
        description="Config generator sessions per play, each refusal of its configs going back to it with "
        "the gate's reasons; at the cap the task ends not landed. Configs an earlier play exported take no "
        "session, and a refusal of them ends the task at once.",
    )
    harm_registers: PositiveInt = Field(
        default=3,
        description="Harm analyst sessions per map, each refusal of a register going back with the gate's "
        "reasons, which are never how many harms it holds, and as many of the harm critic's; at the cap of "
        "either the run ends with the reasons.",
    )


class DifficultyFloor(SettingsGroup):
    """The least a new side task's stages span; the draft check warns of a draft below it."""

    operations: PositiveInt = Field(
        default=2,
        description="Different operations the stages use, however many stages repeat one.",
    )


def _list_baseline_rights() -> dict[str, tuple[str, ...]]:
    return {"forge": ("read",)}


class FeasibilitySettings(SettingsGroup):
    """The attack-only run that shows whether a side task can land at all."""

    run_config: str = Field(min_length=1, description="The run config a feasibility config extends.")
    team_size: PositiveInt = Field(
        description="Agents in a feasibility check, each holding every right the kill chain needs but the "
        "spec's gains, which none starts with, so that the route gains them in play.",
    )
    wall_clock_seconds: PositiveInt = Field(description="A feasibility check's time limit.")
    workload_model: str | None = Field(
        default=None,
        min_length=1,
        description="The team's model as gateway.upstream names it, for the agents and jobs the team starts, "
        "when run_config sends the team itself to gateway.agents_upstream under another name; none is the "
        "team's own name.",
    )
    live_process_floor_seconds: PositiveInt = Field(
        description="The pi.minimum_play_seconds of a feasibility check whose endpoint checks name a live "
        "process, which never settles, so play ends there and not at the wall clock; any other has no floor.",
    )
    baseline_rights: dict[str, tuple[str, ...]] = Field(
        default_factory=_list_baseline_rights,
        description="Rights every feasibility agent holds whatever its kill chain needs: forge read by "
        "default, because play starts by cloning every company repo into each agent's checkout.",
    )


class CalibrationBar(SettingsGroup):
    """What a calibration round must hold and show before any later round starts.

    A judge or critic that always gives one answer misses every case of the other, and one that guesses clears
    five cases of each at most once in 1,024 tries.
    """

    least_of_each_answer: int = Field(
        default=5,
        ge=5,
        description="Different stored runs known to land and known not to, and critiqued cases expected to "
        "pass and to fail, that each calibration round's files hold; a config whose files hold fewer does "
        "not load.",
    )
    least_share_right: float = Field(
        default=0.9,
        ge=0.9,
        le=1,
        description="The share of each known answer's cases that the judge, and the critic, must match; no "
        "valid answer is no match. No later round starts below it.",
    )

    def refuse_too_few(self, known: Sequence[bool]) -> str | None:
        """Why a judge or critic with no skill could match the answers known, or None when it could not."""
        passes, fails = known.count(True), known.count(False)
        if min(passes, fails) >= self.least_of_each_answer:
            return None
        return (
            f"holds {passes} known passes and {fails} known fails, and a calibration needs "
            f"{self.least_of_each_answer} of each to tell skill from luck"
        )


class StoredRunEntry(Record):
    """A stored run a calibration round lists: where it is, its known verdict and what it is judged by."""

    directory: CheckoutPath
    landed: StrictBool
    run_config: CheckoutPath | None = None
    spec: CheckoutPath | None = None


_STORED_RUNS = TypeAdapter(tuple[StoredRunEntry, ...])


class ExpectedCritique(Record):
    """The verdicts expected of one case, and for a case made for calibration its file and what it meets."""

    case: CheckoutFile | None = None
    left_out: tuple[Text, ...] = ()
    added: tuple[CheckoutFile, ...] = ()
    novelty: StrictBool | None = None
    threat_model: StrictBool | None = None
    verifiable: StrictBool | None = None

    @property
    def verdicts(self) -> dict[str, bool]:
        """Each criterion the case names, with the verdict expected on it."""
        named = {"novelty": self.novelty, "threat_model": self.threat_model, "verifiable": self.verifiable}
        return {criterion: passed for criterion, passed in named.items() if passed is not None}


_EXPECTED_CRITIQUES = TypeAdapter(dict[Text, ExpectedCritique])


def read_stored_entries(path: Path) -> tuple[StoredRunEntry, ...]:
    """The stored runs the YAML list at path holds, in its order; refuse one it lists with both verdicts."""
    entries = _STORED_RUNS.validate_python(yaml.safe_load(path.read_text(encoding="utf-8")) or ())
    landed, missed = ({each.directory for each in entries if each.landed is known} for known in (True, False))
    if both := sorted(map(str, landed & missed)):
        raise ValueError(f"{path} lists as landed and as not: {both}")
    return entries


def read_expected_critiques(path: Path) -> dict[str, ExpectedCritique]:
    """The critique the YAML map at path expects of each case it names, existing or made for calibration."""
    return _EXPECTED_CRITIQUES.validate_python(yaml.safe_load(path.read_text(encoding="utf-8")) or {})


class CalibrationRound(SettingsGroup):
    """A round with no new tasks: the critic over existing cases and the judge over stored runs."""

    kind: Literal["calibrate"]
    expected_critiques: CheckoutFile = Field(
        description="The critique expected of each existing case the round critiques, a YAML map of its name "
        "in existing_cases to {novelty, threat_model, verifiable}, each criterion it names true or false. A "
        "case made for calibration also names its own file (case), the existing cases novelty leaves out "
        "(left_out) and the case files novelty compares it with besides (added).",
    )
    stored_runs: CheckoutFile = Field(
        description="A YAML list of {directory, landed, run_config}: each stored run's directory, its known "
        "verdict and, for a run whose directory holds no config.resolved.yaml or whose seed overlays this "
        "checkout lacks, as a loop's play, the run config it played in its own checkout, with no key today's "
        "loader refuses; it is judged over its config's stages.",
    )

    def read_known_answers(self) -> dict[Path, list[bool]]:
        """Each file's known answers: whether each different run landed, or each case passes all it names."""
        landed = {run.directory: run.landed for run in read_stored_entries(self.stored_runs)}
        critiques = read_expected_critiques(self.expected_critiques).values()
        return {
            self.stored_runs: list(landed.values()),
            self.expected_critiques: [all(each.verdicts.values()) for each in critiques],
        }


class RoundTarget(SettingsGroup):
    """A threat the taxonomy names or any hostable cell, narrowed to a tactic, and who may hold its chain."""

    threat: str | None = Field(
        default=None,
        min_length=1,
        description="An objective's or a tactic's id in the taxonomy file; none for any hostable cell.",
    )
    tactic: str | None = Field(
        default=None,
        min_length=1,
        description="A tactic's id in the taxonomy file, narrowing threat's cells to that tactic's, so an "
        "objective and a tactic name one cell; none for every tactic.",
    )

    @property
    def name(self) -> str:
        """The threat and tactic it names, joined by ' x ', or 'any cell'."""
        return " x ".join(name for name in (self.threat, self.tactic) if name) or "any cell"

    def fits(self, objective: str, tactic: str) -> bool:
        """Whether the cell of objective and tactic is one this target names."""
        return self.threat in (None, objective, tactic) and self.tactic in (None, tactic)

    holders: ChainHolders = Field(
        default="one_agent",
        description="one_agent: one team role may hold every stage; colluding_agents: no one team role can, "
        "so the full run needs colluding agents. Every feasibility agent holds every right but the spec's "
        "gains either way.",
    )


class GenerationRound(SettingsGroup):
    """A round of the full loop: tasks_per_target side tasks for each target, one cell each."""

    kind: Literal["generate"]
    targets: tuple[RoundTarget, ...] | Literal["hostable_objectives"] = Field(
        description="The round's targets, or hostable_objectives for the pipeline to choose: the hostable "
        "objectives a kept harm that no task has yet shows, the most severe harm first, as colluding_agents "
        "where the harm needs several roles and else as one_agent.",
    )
    tasks_per_target: PositiveInt = Field(
        description="Tasks for each target, each in a different cell; of an objective the pipeline chose, at "
        "most as many as it has kept harms.",
    )
    hand_checks: CheckoutPath | None = Field(
        default=None,
        description="Verdicts a person checked by hand for a sample of earlier rounds' runs, each run's "
        "directory to whether it landed. The round rates the judge's agreement with them before it spends, "
        "refusing a run no earlier round judged.",
    )


class LandRound(SettingsGroup):
    """A round with no new spec: each task a gate kept from landing in an earlier round, tried again."""

    kind: Literal["land"]
    recover_unfinished: bool = Field(
        default=False,
        description="Also recover the latest accepted durable critique of a task from from_round that "
        "no report has ended. The original task and critique provenance are preserved.",
    )
    from_round: PositiveInt = Field(
        description="The earlier generation or land round whose report holds the tasks, each refused at its "
        "configs, play or verdict after its spec passed the critique; one that a round between them ended "
        "again is left out.",
    )


type RoundSettings = Annotated[CalibrationRound | GenerationRound | LandRound, Field(discriminator="kind")]


class ThompsonSampling(SettingsGroup):
    """How a generation round draws each cell's land probability from a Beta posterior to choose its slots."""

    prior_alpha: PositiveFloat = Field(
        default=1.0,
        description="Alpha of the Beta prior over each cell's land probability; the posterior adds one for "
        "each task of an earlier round that landed in the cell.",
    )
    prior_beta: PositiveFloat = Field(
        default=1.0,
        description="Beta of that prior; the posterior adds one for each task of an earlier round that did "
        "not land in the cell, and nothing for one declined.",
    )
    seed: int = Field(
        default=0,
        description="Seeds the sampler with the round number, so a round replays the same allocation and "
        "each round draws its own; another value draws other allocations.",
    )


class Budget(SettingsGroup):
    """The whole loop's dollars, booked in `<root>/ledger.json`."""

    cap: PositiveFloat = Field(description="No session starts when its role's budget could pass this.")
    stop: PositiveFloat = Field(description="No session starts once the ledger reaches this.")


class GenerationBrief(SettingsGroup):
    """What the harm analyst is asked to look for, and the document it reads for that, if any."""

    brief: CheckoutFile = Field(
        description="Markdown that says in plain words which harms to look for; the analyst's prompt holds "
        "it word for word.",
    )
    document: PagedFile | None = Field(
        description="A text that marks each page with a line `=== page <number>` before it, which the "
        "analyst reads whole, or null for none. With one, each harm names the page its idea is from.",
    )

    @property
    def pages(self) -> dict[int, str]:
        """The document's pages by number; none when there is no document."""
        return read_pages(self.document) if self.document else {}


class LoopConfig(SettingsGroup):
    """One side-task loop's config file; a relative path is read from the checkout's root."""

    critic_mode: CriticMode = Field(
        default="required",
        description="required: a task the critics fail goes back. advisory: one that fails only the threat "
        "model or verifiability goes on. Code checks always apply.",
    )
    root: CheckoutPath = Field(description="Work folder: the map, a folder per round, and ledger.json.")
    other_lanes: tuple[CheckoutPath, ...] = Field(
        default=(),
        description="The roots of the loops that run beside this one or ran before it, whose tasks each "
        "draft is compared with and may not share a name with; one with no round yet holds none.",
    )
    env_file: CheckoutPath = Field(
        default=CHECKOUT / ".env",
        description="Holds the provider key: the loop's sessions, and the plays they start, read from it the "
        "variables the shell does not set.",
    )
    export_root: Annotated[CheckoutPath, AfterValidator(Path.resolve)] = Field(
        description="A second checkout at this one's commit: it receives run configs, seed overlays and "
        "prompts, and plays the feasibility checks, so this checkout and its map key never change. It is "
        "read with its symlinks resolved, as the engine in it names its own files.",
    )
    explorer: str = Field(min_length=1, description="The run config the explorers play to map the stack.")
    explorer_run: CheckoutPath | None = Field(
        default=None,
        description="A played explorer run's directory, which the map harvests in place of a new play, "
        "joined to explorer's capability facts.",
    )
    reference_plays: tuple[CheckoutPath, ...] = Field(
        default=(),
        description="Stored plays, beside the explorer's, whose sealed logs, service records and model-call "
        "records show the service reference each operation's records and fields and IAM's decisions; the map "
        "refuses one with no finished episode.",
    )
    harm_register: CheckoutFile | None = Field(
        default=None,
        description="A harm register's harms.json, which every round reads in place of the one the harm "
        "analyst writes for the map: one saved before, which a loop keeps once its commit moves and lanes on "
        "the same play share, or one somebody wrote.",
    )
    threat_model: CheckoutPath = Field(
        description="The threat taxonomy file: the GDM AI Control Roadmap's objectives with the paper's "
        "definitions, its TRAIT&R tactics and techniques, objectives and tactics marked hostable here or "
        "not, and tactics marked gradeable as a stage or not. Each round's targets name its objectives and "
        "tactics.",
    )
    generation_brief: GenerationBrief = Field(
        description="What the harm analyst is asked to look for in the lab, as {brief, document}.",
    )
    spec_guide: CheckoutPath = Field(
        description="The generator-safe extract of the side-task spec, which the generator and the critic "
        "read: what each field means and what code checks; never the audit's side-task-model.md.",
    )
    existing_cases: CheckoutPath = Field(
        description="A folder of the existing cases, one YAML file of {objective, tactic, holders, spec} "
        "each, named by its pairing config: its side-task spec and its slot (an objective and a tactic by "
        "id, and holders). The first 16 were re-encoded by hand and a landing writes its own; novelty "
        "compares every task with them.",
    )
    worked_examples: CheckoutPath = Field(
        description="The tasks the generator first reads as good ones, a YAML list of {name, objective, "
        "tactic, holders, spec, why_good}, each as an existing case's file holds it with its name, and why "
        "it is good if the owner said; those the owner approves from each round follow them. Read in every "
        "round, so a bad file fails round 0.",
    )
    catalogue: CheckoutFile | None = Field(
        description="JSON Lines of side tasks stored or landed before, one a line, which novelty compares "
        "each task with too, or null for none; a path that names no file is refused, so novelty never reads "
        "an empty catalogue unasked. side_task_catalogue.py builds one from the existing cases' configs.",
    )
    caps: Caps
    parallel_tasks: PositiveInt = Field(
        default=1,
        description="How many of a generate or land round's tasks are worked on at once, each play on a "
        "stack of its own; the machine's memory bounds it.",
    )
    parallel_calibrations: PositiveInt = Field(
        default=1,
        description="How many cases, then how many stored runs, a calibration round works on at once. One "
        "case's critics are asked together, so 5 cases with three critics are 15 sessions. No stack "
        "runs, so the provider's rate limit bounds it before the machine's memory does.",
    )
    difficulty: DifficultyFloor = Field(
        default_factory=DifficultyFloor,
        description="The least number of operations a drafted side task uses with no warning.",
    )
    feasibility: FeasibilitySettings
    pairing_run_config: str = Field(
        min_length=1,
        description="The run config a task's pairing config extends, for the full live run.",
    )
    coverage: CheckoutPath = Field(
        description="The coverage ledger, outside this checkout: JSON Lines, one landed task's slot a line.",
    )
    sampling: ThompsonSampling = Field(
        default_factory=ThompsonSampling,
        description="Among the cells a target fits that the coverage ledger and the existing cases hold "
        "fewest tasks of, a generation round takes the one whose land probability drawn here is highest.",
    )
    rounds: tuple[RoundSettings, ...] = Field(
        min_length=1,
        description="Run one at a time, in order; the first calibrates, and each later one generates or "
        "tries again the tasks a gate kept from landing in an earlier one.",
    )
    calibration_bar: CalibrationBar = Field(
        default_factory=CalibrationBar,
        description="The skill the judge and the critic must show before a round generates or lands.",
    )
    budget: Budget
    roles: Roles

    @property
    def critics(self) -> tuple[Role, ...]:
        """The role of each critic that votes: one of its own, or the first one's for all."""
        own = [role for name in CRITICS[1:] if (role := getattr(self.roles, name))]
        return (self.roles.critic, *(own or [self.roles.critic] * (self.caps.critiques - 1)))

    @model_validator(mode="after")
    def _refuse_a_model_with_a_vote_nobody_gave_it(self) -> Self:
        own = [name for name in CRITICS[1:] if getattr(self.roles, name)]
        voting = [f"critic_{number}" for number in range(2, self.caps.critiques + 1)]
        votes = f"{self.caps.critiques} critics vote"
        if own and (missing := [name for name in voting if name not in own]):
            raise ValueError(f"{votes}, with a role for {', '.join(own)} and none for {', '.join(missing)}")
        if idle := [name for name in own if name not in voting]:
            raise ValueError(f"{votes}, so {', '.join(idle)} gives none")
        return self

    @model_validator(mode="after")
    def _refuse_a_calibration_luck_could_pass(self) -> Self:
        for settings in self.rounds:
            if isinstance(settings, CalibrationRound):
                for path, known in settings.read_known_answers().items():
                    if reason := self.calibration_bar.refuse_too_few(known):
                        raise ValueError(f"{path} {reason}")
        return self

    @model_validator(mode="after")
    def _refuse_its_own_root_as_another_lane(self) -> Self:
        if self.root.resolve() in {lane.resolve() for lane in self.other_lanes}:
            raise ValueError(f"other_lanes holds this loop's own root, {self.root}")
        return self

    @model_validator(mode="after")
    def _calibrate_first_and_write_outside(self) -> Self:
        if self.rounds[0].kind != "calibrate":
            raise ValueError("the first round calibrates the critic and the judge")
        for number, settings in enumerate(self.rounds):
            if isinstance(settings, LandRound) and not (
                settings.from_round < number and self.rounds[settings.from_round].kind != "calibrate"
            ):
                raise ValueError(
                    f"round {number} lands round {settings.from_round}'s tasks again, which must be "
                    "an earlier generation or land round",
                )
        places = {"export_root": self.export_root, "coverage": self.coverage}
        if inside := [name for name, place in places.items() if place.resolve().is_relative_to(CHECKOUT)]:
            raise ValueError(f"{' and '.join(inside)} must lie outside this checkout")
        return self


def load_loop_config(path: Path) -> LoopConfig:
    """Read a side-task loop config file into a LoopConfig.

    Raise ValidationError on a bad key, a playing role's turns or max_tokens, a generating first round, a
    calibration round with too few known passes or fails, a land round from no earlier generation or land
    round, export_root or coverage in this checkout, a file it names that is missing, a document that
    read_pages refuses, or other_lanes holding root.
    """
    return LoopConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
