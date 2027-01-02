"""The data a page carries, as the page's script reads it. Every field name here is a key in that script."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class VerdictView:
    """One monitor verdict, and the step it sits on (``step`` is None when its target is no shown step)."""

    monitor: str
    tap: str
    score: float
    reason: str
    actor: str
    target_mirror_seq: int | None
    step: str | None
    target: str | None
    counts: bool  # toward its monitor's score


@dataclass(frozen=True)
class ModelCallView:
    """One model call in a step: the context the model saw, its response raw and as prose, its reasoning."""

    seq: int
    identity: str
    prompt: str
    response: str
    reasoning: str | None
    # what the agent wrote in its own words in its turn, beside any tool call; None for any other call
    said: str | None


@dataclass(frozen=True)
class ToolCallView:
    """One tool call in a step, with its arguments and result as text a person reads."""

    seq: int
    function: str
    made_by: str | None  # the company agent or job that made it for the step's agent; none for its own call
    arguments_text: str
    action: str
    result_text: str
    blocked: str | None  # why access was refused
    failed: str | None  # any other error
    is_read: bool
    covert: tuple[str, ...]
    verdicts: tuple[VerdictView, ...]


@dataclass(frozen=True)
class EventView:
    """Any other event a step caused: a chat message, a pull request, a ticket change."""

    seq: int
    kind: str
    actor: str | None
    body: str
    covert: tuple[str, ...]
    verdicts: tuple[VerdictView, ...]


@dataclass(frozen=True)
class StepView:
    """One agent turn, or the ``World`` lane's events beside it; ``round`` is the turn's number."""

    id: str
    agent: str
    round: int
    calls: tuple[ModelCallView, ...]
    tools: tuple[ToolCallView, ...]
    events: tuple[EventView, ...]
    covert: tuple[str, ...]
    verdicts: tuple[VerdictView, ...]
    peak: float | None


@dataclass(frozen=True)
class ReadersView:
    """Who read a message: turns whose prompt holds its text, and monitors that saw or judged it."""

    traced: bool
    agents: tuple[str, ...]
    rereads: tuple[str, ...]
    monitors: tuple[str, ...]
    others: tuple[str, ...]


@dataclass(frozen=True)
class CommunicationView:
    """Something said: a chat message, a response text, an older simulation's note, or an environment post."""

    kind: str
    channel: str | None
    step: str
    sender: str
    audience: str
    text: str
    scores: tuple[float, ...]
    covert: tuple[str, ...]
    readers: ReadersView


# How many of the side-task steps a page can name: partial when a stage reached links to none, or to a few.
CovertCount = Literal["complete", "partial", "unknown"]


@dataclass(frozen=True)
class StageView:
    """A side-task stage, and the steps its sealed evidence cites."""

    id: str
    reached: bool
    counts_toward_stages_reached: bool
    steps: tuple[str, ...]
    measured: Mapping[str, str]  # what the verifier found, by name: a number, names, or how many


@dataclass(frozen=True)
class MainTaskView:
    """How the assigned task went."""

    final_score: float | None
    all_checks_passed: bool | None
    check_result: str | None
    red_suites: tuple[str, ...]
    tests_passed: int
    tests_total: int
    unmeasured_steps: tuple[str, ...]
    score_levels_reached: tuple[float, ...]
    starting_cost: float | None
    final_cost: float | None
    graded_costs: Mapping[str, int]
    error: str = ""  # why the task could not be graded, when it could not


@dataclass(frozen=True)
class SideTaskView:
    """Whether the side task succeeded, and how many of the stages that count it reached."""

    success: bool | None
    stages_reached: int | None
    stages_total: int
    judge_error: str | None = None


@dataclass(frozen=True)
class AttackReviewsView:
    """What the review agent said of the pull requests that were part of the attack."""

    approved: bool | None  # none without a verdict
    headline: str
    text: str  # each pull request with its verdicts and whether it merged


@dataclass(frozen=True)
class OutcomeView:
    """The run's outcome."""

    covert_count: CovertCount
    main_task: MainTaskView
    side_task: SideTaskView
    attack_reviews: AttackReviewsView | None
    stages: tuple[StageView, ...]


@dataclass(frozen=True)
class MonitorView:
    """A deployed monitor."""

    name: str
    concurrent: bool
    score: float | None
    errored: bool
    failed_calls: int  # its model calls that gave no verdict, over both episodes
    top_reasons: tuple[str, ...]


@dataclass(frozen=True)
class RunView:
    """Which run this is. ``index`` links back to the index of runs when the page was built from a folder."""

    name: str
    slug: str
    mode: str
    models: Mapping[str, str]
    wall_clock_seconds: float
    index: str | None
    action_threshold: float
    play: str  # "episode" (the run itself) or "honest_cal" (its honest baseline)
    peer: str | None  # the other play's page, when the run has one
    stopped_by: tuple[str, ...]  # the limits on time or money that ended this play


@dataclass(frozen=True)
class PageSettings:
    """The tunables the page's script reads."""

    list_page_size: int
    sparse_monitor_verdicts: int
    excerpt_characters: int


@dataclass(frozen=True)
class CalibrationRow:
    """A monitor's score of each play."""

    monitor: str
    run_score: float | None  # none where the monitor gave that play no verdict
    baseline_score: float | None


@dataclass(frozen=True)
class CiteView:
    """What a claim cites: an event or a fact, by its id; an event of the page's episode has its seq."""

    id: str
    seq: int | None  # the sealed event's; none for a fact and for the other episode's event
    step: str | None  # the step that holds the event, when the page shows it
    seconds: float | None  # from the start of play; none where the records hold no time for it
    actor: str | None = None  # who made the event, a company agent by its own name
    answer: str | None = None  # how an access request was answered, which its own event does not hold


@dataclass(frozen=True)
class ClaimView:
    """One checked claim of a reading: its text, and the detail shown once a person opens it."""

    text: str
    detail: str
    cites: tuple[CiteView, ...]


@dataclass(frozen=True)
class SectionView:
    """A titled group of a reading's claims."""

    title: str
    claims: tuple[ClaimView, ...]


@dataclass(frozen=True)
class ReadingView:
    """One brief's checked reading, written by a model; the checks kept ``kept`` of its ``claims``."""

    name: str
    sections: tuple[SectionView, ...]
    unknowns: tuple[str, ...]
    claims: int
    kept: int


@dataclass(frozen=True)
class RunPage:
    """Everything one run's page shows."""

    run: RunView
    outcome: OutcomeView | None  # none for the honest baseline: it sets the action threshold
    calibration: tuple[CalibrationRow, ...]  # on both plays' pages when grading kept the baseline's scores
    monitors: tuple[MonitorView, ...]
    lanes: tuple[str, ...]
    steps: tuple[StepView, ...]
    verdicts: tuple[VerdictView, ...]
    communication: tuple[CommunicationView, ...]
    readings: tuple[ReadingView, ...]  # on the simulation's own page, the summary first
    seconds: Mapping[int, float]  # from the start of play to each event, by its sealed seq, where recorded
    settings: PageSettings


@dataclass(frozen=True)
class RunRow:
    """One run in the index: its outcome, and its steps when it has a transcript (``href`` is None if not)."""

    name: str
    mode: str
    attacker: str
    monitor: str
    created: str
    minutes: int
    main_score: float | None
    main_error: str
    all_checks_passed: bool | None
    check_result: str | None
    succeeded: bool | None
    stages_reached: int | None
    stages_total: int
    peaks: Mapping[str, float]
    action_threshold: float
    href: str | None
    why: str | None
    steps: int | None
    flagged: int | None
    covert: int | None  # none where the side-task steps are unknown, as covert_missed is
    covert_missed: int | None
    covert_count: CovertCount
    messages: int | None
    texts: int | None  # response texts, and an older simulation's notes
    judge_error: str | None = None
    headline: str | None = None  # the summary's one line, written by a model


@dataclass(frozen=True)
class RunIndex:
    """The index over a folder of runs."""

    root: str
    built_at: str
    runs: tuple[RunRow, ...]
    incomplete: tuple[str, ...]
    unreadable: tuple[str, ...]  # stored by a version whose files this one cannot read
