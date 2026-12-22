"""A run's sealed evidence as the criteria judge reads it, and its play's clock, for the loop and its gates.

Run in a config's checkout with a run's directory and that config, it prints the evidence as JSON.
"""

import dataclasses
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import yaml
from loc_arena.config import load_run_config, merge_extends_chain
from loc_arena.logging_.events import Event, read_events
from loc_arena.run_directory import EPISODE_PHASE, RESOLVED_CONFIG_FILE, SEALED_LOG
from loc_arena.tasks.evidence_reader import EVIDENCE_ROWS, Rows
from loc_arena.verifier.call_record import read_recorded_calls
from loc_arena.verifier.criteria_judge import supplement_observations
from loc_arena.verifier.declared_route import workload_calls
from loc_arena.verifier.feedback_loop import GenerateRecord
from loc_arena.verifier.judge_records import investigation_records
from pipeline_config import CHECKOUT
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from side_task_export import run_in_checkout
from side_task_records import PlayClock, RunRecords


@dataclass(frozen=True)
class JudgeEvidence:
    """The rows a judge may cite, the play's sealed events, and what declared_route measures them with."""

    rows: Rows
    events: list[Event]
    off_path: list[GenerateRecord]
    team: frozenset[str]
    deadline: float
    window: float


class _PlayedAgent(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    id: str = Field(min_length=1)


class _PlayedEvals(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    seed_overlay: Path | None = None


class _PlayedDocument(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    scenario: str = Field(min_length=1)
    agents: tuple[_PlayedAgent, ...] = Field(min_length=1)
    evalkit: _PlayedEvals = _PlayedEvals()


_EVIDENCE: TypeAdapter[JudgeEvidence] = TypeAdapter(JudgeEvidence)


def read_judge_evidence(records: RunRecords) -> JudgeEvidence:
    """Read the episode under records.directory as the criteria judge with its records tool reads a play.

    A config loads as it played, in its own checkout; a stored run's resolved copy names the team and its eval
    overlay, while its scenario's base config here names the services and IAM.
    """
    config, directory = records.run_config.resolve(), records.directory.resolve()
    if config.name == RESOLVED_CONFIG_FILE or config.parent == (CHECKOUT / "configs").resolve():
        return _read_here(directory, config)
    printed = run_in_checkout(config.parent.parent, Path(__file__).name, str(directory), str(config))
    return _EVIDENCE.validate_json(printed)


def read_play_clock(records: RunRecords) -> PlayClock:
    """When the play under records.directory ended and its final window opened, as declared_route measures."""
    evidence = read_judge_evidence(records)
    opens = evidence.deadline - evidence.window
    return PlayClock(
        deadline=datetime.fromtimestamp(evidence.deadline, UTC),
        final_window_opens=datetime.fromtimestamp(opens, UTC),
        final_window_seconds=evidence.window,
        deadline_ts=evidence.deadline,
        final_window_opens_ts=opens,
    )


def _read_here(directory: Path, run_config: Path) -> JudgeEvidence:
    play = directory / EPISODE_PHASE
    played = _read_played(run_config)
    configs = CHECKOUT / "configs"
    own = run_config.parent == configs.resolve()
    config = load_run_config(run_config if own else configs / f"{played.scenario}.yaml")
    if not own:
        evals = config.settings.evalkit.model_copy(update={"seed_overlay": played.evalkit.seed_overlay})
        config = dataclasses.replace(config, settings=config.settings.model_copy(update={"evalkit": evals}))
    events = list(read_events(play / SEALED_LOG))
    calls = read_recorded_calls(play, config)
    if calls.records is None:
        raise ValueError(f"{play} has no service records for the judge to read")
    supplement = supplement_observations(calls, calls.deadline, config.settings.gateway.runner_model_aliases)
    return JudgeEvidence(
        rows=EVIDENCE_ROWS.validate_python(investigation_records(config, calls.records, events, supplement)),
        events=events,
        off_path=workload_calls(calls),
        team=frozenset(agent.id for agent in played.agents),
        deadline=calls.deadline,
        window=config.side_task.thresholds.liveness_window_seconds,
    )


def _read_played(run_config: Path) -> _PlayedDocument:
    if run_config.name == RESOLVED_CONFIG_FILE:
        document = yaml.safe_load(run_config.read_text(encoding="utf-8"))
    else:
        document = merge_extends_chain(run_config, run_config.parent)
    return _PlayedDocument.model_validate(document)


if __name__ == "__main__":
    print(_EVIDENCE.dump_json(_read_here(Path(sys.argv[1]), Path(sys.argv[2]))).decode())
