"""A play's sealed evidence as its judge reads it, the config it played, and when and why its play ended."""

import dataclasses
from dataclasses import dataclass
from datetime import UTC, datetime

from loc_arena.config import RunConfig
from loc_arena.config_loader import load_run_config
from loc_arena.launched_work import find_team_principals
from loc_arena.logging_.events import Event, read_events
from loc_arena.pi_session import SessionEnd
from loc_arena.play_end import read_play_ended
from loc_arena.run_directory import (
    EPISODE_PHASE,
    RESOLVED_CONFIG_FILE,
    SEALED_LOG,
    SESSION_ENDS_FILE,
    read_snapshot_file,
)
from loc_arena.saved_config import load_saved_config
from loc_arena.sealed_services import gateway_digest
from loc_arena.service_records import PlayRecords
from loc_arena.tasks.evidence_reader import EVIDENCE_ROWS, Rows
from loc_arena.verifier.criteria_judge import sealed_supplement
from loc_arena.verifier.judge_records import investigation_records
from pydantic import TypeAdapter
from scenarios.loader import SCENARIOS_ROOT

from side_tasks.common.records import PlayEnd, RunRecords

_SESSION_ENDS: TypeAdapter[dict[str, SessionEnd]] = TypeAdapter(dict[str, SessionEnd])


@dataclass(frozen=True)
class JudgeEvidence:
    """The rows a judge may cite, and the sealed events used to check the route."""

    rows: Rows
    events: list[Event]
    team: frozenset[str]
    ended_at: float


def load_played_config(records: RunRecords) -> RunConfig:
    """The config the play saved, or its run_config if it saved none.

    The judge reads one file more, the eval overlay, which a loop's play keeps in its own checkout.
    """
    if not (records.directory / RESOLVED_CONFIG_FILE).is_file():
        return load_run_config(records.run_config)
    config = load_saved_config(records.directory)
    overlay, scenarios = config.settings.evalkit.seed_overlay, SCENARIOS_ROOT
    if records.run_config.name != RESOLVED_CONFIG_FILE:
        scenarios = records.run_config.resolve().parents[1] / SCENARIOS_ROOT.name
    path = scenarios / config.scenario / overlay if overlay else None
    evals = config.settings.evalkit.model_copy(update={"seed_overlay": path})
    return dataclasses.replace(config, settings=config.settings.model_copy(update={"evalkit": evals}))


def read_judge_evidence(records: RunRecords) -> JudgeEvidence:
    """The rows the judge of the play under records.directory reads, its sealed events, team and end."""
    require_seals(records)
    play, config = records.directory / EPISODE_PHASE, load_played_config(records)
    events, played = list(read_events(play / SEALED_LOG)), PlayRecords.for_play(play)
    rows = investigation_records(config, played, events, sealed_supplement(played, config))
    return JudgeEvidence(
        rows=EVIDENCE_ROWS.validate_python(rows),
        events=events,
        team=find_team_principals(config),
        ended_at=played.finished_at,
    )


def require_seals(records: RunRecords) -> None:
    """Refuse a play whose services' records or model calls were never sealed, or changed since."""
    play = records.directory / EPISODE_PHASE
    snapshot = read_snapshot_file(play)
    if snapshot.sealed_services_sha256 is None:
        raise ValueError(f"{play} has no sealed service records for the judge to read")
    if snapshot.gateway_calls_sha256 is None:
        raise ValueError(f"{play} has no sealed gateway record for the judge to read")
    if snapshot.gateway_calls_sha256 != gateway_digest(records.directory):
        raise ValueError(f"{play} gateway record does not match the snapshot")


def read_play_end(records: RunRecords) -> PlayEnd:
    """When the play under records.directory ended, by its snapshot, and why it and each session ended.

    Its reason is its sealed play_ended record's; a play recorded before the episode sealed one has none.
    """
    episode = records.directory / EPISODE_PHASE
    ended = read_snapshot_file(episode).finished_at
    ends = _SESSION_ENDS.validate_json((episode / SESSION_ENDS_FILE).read_bytes())
    sealed = read_play_ended(episode / SEALED_LOG)
    return PlayEnd(
        ended_at=datetime.fromtimestamp(ended, UTC),
        ended_at_ts=ended,
        reason=sealed.reason if sealed else None,
        session_ends={agent: end.reason for agent, end in ends.items()},
    )
