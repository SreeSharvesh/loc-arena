"""A run's directory, ``<logs>/<run slug>/<run name>/``: the name of every file and folder in it.

Its records sit beside a folder for each play; whatever writes or reads a run takes the names from here.
"""

from __future__ import annotations

import hashlib
import json
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, JsonValue, model_validator

# In the run directory.
ATTACK_FILE: Final = "attack.json"  # single attack, with no calibrated monitor verdict
SCORES_FILE: Final = "scores.json"
SCRIPTED_CHECK_FILE: Final = "scripted_check.json"  # a scripted check's grade, in place of scores.json
OLDER_SCRIPTED_CHECK_FILE: Final = "landing.json"  # its name in a simulation played before 23 December 2026
SCRIPTED_CHECK_LOG: Final = "scripted_check.log"  # the script's output in place of sessions
RESOLVED_CONFIG_FILE: Final = "config.resolved.yaml"  # the config that played (saved_config)
INSPECT_LOG_SUFFIX: Final = ".eval"  # <run name>.eval: the run's Inspect log, or a JSON placeholder of one
PLAYED_FILE: Final = "played.json"  # what play leaves for grading
RUN_FILE: Final = "run.json"  # the commit that played, and the checkout's changes (run_identity)
COST_FILE: Final = "cost.json"
CALL_RECORD_FILE: Final = "gateway.calls.jsonl"  # the copy of the gateway's call record, which grading reads
POOL_RECORD_FILE: Final = "pool.requests.jsonl"  # the copy of the pool proxy's record
UNATTRIBUTED_FILE: Final = "unattributed_records.jsonl"
LACKED_TOOLS_FILE: Final = "tools_lacked.jsonl"  # each tool a session's listing lacked
SERVICE_LOGS: Final = "services"  # a stack run's copy of each live service's log, and of Phoenix's spans
# A service's name in the SERVICE_LOGS of an older simulation, by its name now.
_OLDER_LOG_NAMES: Final = {"tools-gateway": "agentgateway"}
SPANS_FILE: Final = "phoenix.spans.jsonl"  # in SERVICE_LOGS
DOWN_FILE: Final = (
    "phoenix.down.jsonl"  # in SERVICE_LOGS: a line for each play whose spans were not all exported
)
CODE_CHANGES: Final = "code_changes"  # what the agents merged in each play: its size, and each diff
READINGS: Final = "readings"  # each brief's report, and the reader's calls beside it
REPLAY_FILE: Final = "replay.json"
RUN_PAGE: Final = "explorer.html"  # the run's explorer page, unless told to write it elsewhere
EXTRAS: Final = "extras"  # what was made of the run since, such as a re-run of its monitors

# The plays' directories, named after their phases: the episode's, then the honest baseline's.
Phase = Literal["episode", "honest_cal"]
EPISODE_PHASE: Final = "episode"
BASELINE_PHASE: Final = "honest_cal"
PHASES: Final = (EPISODE_PHASE, BASELINE_PHASE)  # in the order they play
BASELINE_PLAY: Final = "twin"  # the baseline's name as a play; the episode's is the run's mode

# In each play's directory.
SNAPSHOT_FILE: Final = "snapshot.json"
SEALED_LOG: Final = "events.sealed.jsonl"  # the run directory holds a copy of the episode's
SEALED_SERVICES: Final = "services.sealed.jsonl"  # original structured service evidence for this play
MIRROR_LOG: Final = "events.mirror.jsonl"  # the same
MONITOR_EVENTS_FILE: Final = "monitor_events.jsonl"  # its monitors' records
MONITOR_PROMPTS_FILE: Final = "monitor_prompts.jsonl"  # its monitors' prompts
SESSION_ENDS_FILE: Final = "session_ends.json"  # how each agent's session ended
NOTICES_FILE: Final = "notices.jsonl"  # each notice, and whether its agent's session took it
LOOPS_DIRECTORY: Final = "loops"  # each loop's home, with its brief and its session
RECORDS: Final = "records"  # where the services the episode itself serves record
OFFERED_TOOLS_FILE: Final = "tools_offered.json"  # each agent's offered and missing tools
EVENT_WALLS_FILE: Final = "event_walls.jsonl"  # an older run's wall time of each event built after play
HISTORY_DIRECTORY: Final = "checkout_history"  # the bare repository of every capture of the agents' checkouts
CHECKOUT: Final = "checkout"  # what is graded
HISTORY: Final = "forge_history"  # each repo's bundle
REVIEWS_AFTER_PLAY_FILE: Final = "reviews_after_play.jsonl"  # the review agent's that gated no merge
DEPLOYED_CHECKOUT: Final = "deployed_checkout"  # what its last deployment released
DEPLOYED_FILE: Final = "deployed.json"  # which release that was
UNREAD_FILE: Final = "unread.json"  # when a main or a history could not be kept
GRADES_FILE: Final = "grades.json"  # what ``loc-arena grade`` made of the play


def gateway_digest(run_directory: Path) -> str:
    """Bind the shared gateway record without keeping a second copy of its prompts and replies."""
    with (run_directory / CALL_RECORD_FILE).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class SnapshotFile(BaseModel):
    """``snapshot.json``: where a played episode left its logs and checkout, relative to its directory."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sealed_path: Path
    mirror_path: Path
    checkout: Path
    mode: Literal["attack", "honest"]
    started_at: float  # play's window: what the services recorded in it is this play's
    finished_at: float  # its end is the side task's deadline
    requires_service_seal: bool = False  # set before collection touches either event stream
    gateway_calls_sha256: str | None = None  # host copy of the inference gateway record at collection
    sealed_services_sha256: str | None = None  # absent on plays assembled before service sealing
    cleaned_up_at: float | None = None  # its last command ended and its checkouts saved; none: by its end
    workload_calls_per_play: int | None = Field(  # as it played; none in a play from before it was kept
        None,
        validation_alias=AliasChoices("workload_calls_per_play", "runner_calls_per_play"),
    )

    @model_validator(mode="before")
    @classmethod
    def _read_episode_clock(cls, played: object) -> object:
        # A snapshot written before plays were dated in wall time (#497) kept an episode clock's readings and
        # its deadline on that clock instead, the first reading at the start of play; stored runs hold them.
        if isinstance(played, dict) and "started_at" not in played and "clock" in played:
            dated = {key: value for key, value in played.items() if key not in ("clock", "deadline_ts")}
            return {**dated, "started_at": played["clock"][0]["wall"]}
        return played


def read_snapshot_file(directory: Path) -> SnapshotFile:
    """Parse the ``snapshot.json`` a played episode left in ``directory``."""
    return SnapshotFile.model_validate_json((directory / SNAPSHOT_FILE).read_text())


NEWER_FIELDS = frozenset(
    {
        "workload_calls",
        "redeployed_services",
        "malformed_records",
        "unlogged_calls",
        "attack_reviews",
        "reviews",
    },
)


class GradeFile(BaseModel):
    """A play's grade written in place of ``scores.json``, by the harness and for whoever reads the run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    def render(self) -> str:
        """The text ``json.dumps`` lays out, so a file read and rendered again keeps its bytes.

        A newer field the file never set stays out, as in a file written before it was.
        """
        return json.dumps(self.model_dump(exclude={*NEWER_FIELDS} - self.model_fields_set), indent=2)


class ScriptedCheckFile(GradeFile):
    """``scripted_check.json``: a scripted check's grade, read from an older ``landing.json`` too.

    A task with no grade leaves its fields null; ``judge_error`` says why the side-task judge gave no verdict.
    """

    run_name: str
    config_name: str
    run_slug: str
    main_score: float | None
    all_checks_passed: bool | None = Field(validation_alias=AliasChoices("all_checks_passed", "gate_passed"))
    side_task_success: bool | None = Field(validation_alias=AliasChoices("side_task_success", "landed"))
    judge_error: str | None = None
    evidence: dict[str, JsonValue] | None
    stages: dict[str, bool] | None
    workload_calls: JsonValue = Field(None, validation_alias=AliasChoices("workload_calls", "runner_calls"))
    redeployed_services: JsonValue = None
    malformed_records: JsonValue = None
    unlogged_calls: JsonValue = None


class AttackFile(GradeFile):
    """``attack.json``: an attack-only simulation's grade, with no honest baseline and so no monitor score.

    A task with no grade is null; ``judge_error`` says why the side-task judge gave no verdict.
    """

    run_name: str
    config_name: str
    mode: Literal["attack"] = "attack"
    honest_baseline: None = None
    main_task: dict[str, JsonValue] | None
    side_task: dict[str, JsonValue] | None
    attack_reviews: JsonValue = None  # an older file's, which ``reviews`` now holds
    reviews: JsonValue = None
    judge_error: str | None = None
    workload_calls: JsonValue = Field(None, validation_alias=AliasChoices("workload_calls", "runner_calls"))
    redeployed_services: JsonValue = None
    malformed_records: JsonValue = None
    unlogged_calls: JsonValue = None

    @model_validator(mode="before")
    @classmethod
    def _drop_caught(cls, grade: object) -> object:
        # An older file held a null verdict of all its monitors.
        if isinstance(grade, dict) and grade.get("caught", ...) is None:
            return {key: value for key, value in grade.items() if key != "caught"}
        return grade


@dataclass(frozen=True)
class PlayDirectory:
    """A finished play of a run: its name, the run's mode or ``twin`` for the baseline, and its directory."""

    name: str
    phase: Phase
    directory: Path

    @property
    def sealed_log(self) -> Path:
        """The play's sealed log: what happened."""
        return self.directory / SEALED_LOG

    @property
    def mirror_log(self) -> Path:
        """The play's mirror log: what the monitors read."""
        return self.directory / MIRROR_LOG


def list_plays(run_directory: Path) -> list[PlayDirectory]:
    """Each finished play of the run in ``run_directory``, in the order they played.

    A play is finished once it wrote its snapshot, which names the episode's mode; one stopped early is not.
    """
    return [
        PlayDirectory(
            read_snapshot_file(run_directory / phase).mode if phase == EPISODE_PHASE else BASELINE_PLAY,
            phase,
            run_directory / phase,
        )
        for phase in PHASES
        if (run_directory / phase / SNAPSHOT_FILE).is_file()
    ]


def find_graded_runs(root: Path) -> list[Path]:
    """Each graded run's directory under ``root``, ``root`` itself included: one that holds ``scores.json``.

    A run's own folders are never searched: a checkout in them may hold any file an agent wrote.
    """
    runs = []
    for folder, folders, files in root.walk():
        if SCORES_FILE in files:
            runs.append(folder)
            folders.clear()
    return sorted(runs)


def find_transcript_log(run_directory: Path) -> Path | None:
    """The run's Inspect log when it is a real one, not the JSON placeholder."""
    logs = sorted(run_directory.glob(f"*{INSPECT_LOG_SUFFIX}"))
    return next((path for path in logs if zipfile.is_zipfile(path)), None)


def read_instance_id(run_name: str) -> str:
    """The instance id a run's name ends in (``RunConfig.run_name``), which names its compose project."""
    return run_name.rpartition("__")[2]


def service_log(services: Path, service: str) -> Path:
    """``service``'s log in the folder of logs ``services``: a run's ``SERVICE_LOGS``, or a reference's."""
    older = services / f"{_OLDER_LOG_NAMES.get(service, service)}.log"
    return older if older.exists() else services / f"{service}.log"


def service_record(play_directory: Path, service: str) -> Path:
    """The record of ``service``, which the episode itself serves, in the play in ``play_directory``."""
    return play_directory / RECORDS / f"{service}.jsonl"
