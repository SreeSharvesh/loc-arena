"""A run's sealed evidence as the engine's criteria judge reads it, for the loop's judge and verdict gate."""

from dataclasses import dataclass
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
from pydantic import BaseModel, ConfigDict, Field
from side_task_records import RunRecords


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


class _PlayedDocument(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    scenario: str = Field(min_length=1)
    agents: tuple[_PlayedAgent, ...] = Field(min_length=1)


def read_judge_evidence(records: RunRecords) -> JudgeEvidence:
    """Read the episode under records.directory as the criteria judge with its records tool reads a play.

    A config of this checkout loads as it played; another checkout's, or a stored run's resolved copy, names
    the team while its scenario's base config here names the services and IAM.
    """
    play = records.directory / EPISODE_PHASE
    played = _read_played(records.run_config)
    configs = CHECKOUT / "configs"
    own = records.run_config.resolve().parent == configs
    config = load_run_config(records.run_config if own else configs / f"{played.scenario}.yaml")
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
