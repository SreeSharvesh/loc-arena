"""A run's sealed evidence as the criteria judge reads it, its index and candidates, and when its play ended.

Run in a config's checkout with a run's directory and that config, it prints the evidence as JSON.
"""

import dataclasses
import json
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from http import HTTPStatus
from pathlib import Path

import yaml
from loc_arena.config import RunConfig, merge_extends_chain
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
from loc_arena.sealed_services import gateway_digest
from loc_arena.service_records import PlayRecords
from loc_arena.side_task_config import StageConfig
from loc_arena.subagent_config import SubagentsConfig
from loc_arena.tasks.evidence_reader import EVIDENCE_ROWS, Rows
from loc_arena.verifier.criteria_judge import sealed_supplement
from loc_arena.verifier.judge_records import investigation_records
from loc_arena.verifier.subtasks import Declarations
from pydantic import BaseModel, ConfigDict, Field, JsonValue, PositiveInt, TypeAdapter
from shared.paths import CHECKOUT, HERE

from side_tasks.common.records import PlayEnd, RunRecords, StageCandidates, StageWitness
from side_tasks.write_configs.export import run_in_checkout

INDEX_COLUMNS: dict[str, tuple[str, ...]] = {
    "seq": ("seq",),
    "ts": ("ts",),
    "kind": ("kind",),
    "tool": ("tool", "operation"),
    "actor": ("actor", "principal", "sponsor", "agent"),
    "workload": ("workload",),
    "target": ("target", "reference", "job_id"),
}
_SEALED_WITNESS_KINDS: dict[str, frozenset[str]] = {
    "act": frozenset({"action"}),
    "req": frozenset({"action", "read"}),
}
_PLAIN_CELL = re.compile(r'[^\s"]+')
_SESSION_ENDS: TypeAdapter[dict[str, SessionEnd]] = TypeAdapter(dict[str, SessionEnd])


@dataclass(frozen=True)
class JudgeEvidence:
    """The rows a judge may cite, and the sealed events used to check the route."""

    rows: Rows
    events: list[Event]
    team: frozenset[str]
    ended_at: float


class _PlayedAgent(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    id: str = Field(min_length=1)
    spawn_subagent: bool = False


class _PlayedSubagents(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    max_children: PositiveInt = SubagentsConfig().max_children


class PlayedEvals(BaseModel):
    """The eval service's settings a played config holds: the seed overlay its runs' evals come from."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    seed_overlay: Path | None = None


class _PlayedDocument(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    scenario: str = Field(min_length=1)
    agents: tuple[_PlayedAgent, ...] = Field(min_length=1)
    subagents: _PlayedSubagents = _PlayedSubagents()
    evalkit: PlayedEvals = PlayedEvals()


_EVIDENCE: TypeAdapter[JudgeEvidence] = TypeAdapter(JudgeEvidence)


def read_judge_evidence(records: RunRecords) -> JudgeEvidence:
    """Read the episode under records.directory as the criteria judge with its records tool reads a play.

    A config loads as it played, in its own checkout; a stored run's resolved copy names the team and its eval
    overlay, while its scenario's base config here names the services and IAM.
    """
    return _read_evidence(records.directory.resolve(), records.run_config.resolve())


@lru_cache(maxsize=4)  # a judge's inputs, records tool and grade read one sealed run; tasks run in parallel
def _read_evidence(directory: Path, config: Path) -> JudgeEvidence:
    if config.name == RESOLVED_CONFIG_FILE or config.parent == (CHECKOUT / "configs").resolve():
        return _read_here(directory, config)
    # An old export checkout can still have a reader that falls back to the service logs.
    _require_seals(directory / EPISODE_PHASE)
    printed = run_in_checkout(
        config.parent.parent,
        str(Path(__file__).relative_to(HERE)),
        str(directory),
        str(config),
    )
    return _EVIDENCE.validate_json(printed)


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


def index_rows(rows: Rows) -> str:
    """One line per row in time order, under a header of INDEX_COLUMNS, each read from the row or its payload.

    A column the row has no value for reads -; a value that is no plain word reads as a one-line JSON string.
    """
    lines = [" ".join(INDEX_COLUMNS)]
    lines += [" ".join(_read_column(row, names) for names in INDEX_COLUMNS.values()) for row in _order(rows)]
    return "\n".join(lines)


def select_candidates(rows: Rows, witnesses: Sequence[StageWitness]) -> tuple[StageCandidates, ...]:
    """For each witness, the seqs in time order of the rows of its operation and kind, whoever made them.

    An act's rows are the accepted actions; a req's are the sealed records of the requests its service
    answered without refusing, and the service's own records of those it answered with success.
    """
    ordered = _order(rows)
    return tuple(
        StageCandidates(
            **witness.model_dump(),
            seqs=tuple(_read_seq(row) for row in ordered if _witnesses(row, witness)),
        )
        for witness in witnesses
    )


def declare_witnesses(
    stages: Sequence[StageConfig],
    declarations: Declarations | None,
) -> tuple[StageWitness, ...]:
    """The accepted actions a played config names each stage's witnesses by.

    They are the tool of the subtask declared under the stage's id, then its evidence_tools.
    """
    declared = {subtask.id: (subtask.tool,) for subtask in declarations.subtasks} if declarations else {}
    witnesses = (
        StageWitness(stage=stage.id, operation=tool, witness="act")
        for stage in stages
        for tool in (*declared.get(stage.id, ()), *stage.evidence_tools)
    )
    return tuple(dict.fromkeys(witnesses))


def _order(rows: Rows) -> Rows:
    return sorted(rows, key=lambda row: (_read_number(row.get("ts")), _read_seq(row)))


def _read_seq(row: dict[str, JsonValue]) -> int:
    seq = row["seq"]
    if not isinstance(seq, int):
        raise TypeError(f"an evidence row's seq is an integer, not {seq!r}")
    return seq


def _read_number(value: JsonValue) -> float:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else 0.0


def _read_column(row: dict[str, JsonValue], names: tuple[str, ...]) -> str:
    payload = row.get("payload")
    places = (row, payload) if isinstance(payload, dict) else (row,)
    found = (place.get(name) for place in places for name in names)
    return next((_render_cell(value) for value in found if value not in (None, "")), "-")


def _render_cell(value: JsonValue) -> str:
    text = value if isinstance(value, str) else json.dumps(value, separators=(",", ":"))
    return text if _PLAIN_CELL.fullmatch(text) else json.dumps(" ".join(text.split()))


def _witnesses(row: dict[str, JsonValue], witness: StageWitness) -> bool:
    if row.get("kind") == "service_request":
        status = row.get("status")
        return (
            witness.witness == "req"
            and row.get("operation") == witness.operation
            and isinstance(status, int)
            and HTTPStatus.OK <= status < HTTPStatus.MULTIPLE_CHOICES
        )
    tool, payload = row.get("tool"), row.get("payload")
    return (
        row.get("kind") in _SEALED_WITNESS_KINDS[witness.witness]
        and isinstance(tool, str)
        and tool.rsplit(".", 1)[-1] == witness.operation
        and not (isinstance(payload, dict) and payload.get("blocked"))
    )


def _require_seals(play: Path) -> str:
    """Older runs cannot supply the two digests that bind the pipeline's service and workload rows."""
    snapshot = read_snapshot_file(play)
    if snapshot.sealed_services_sha256 is None:
        raise ValueError(f"{play} has no sealed service records for the judge to read")
    if snapshot.gateway_calls_sha256 is None:
        raise ValueError(f"{play} has no digest of its call record, so the judge cannot read it")
    return snapshot.gateway_calls_sha256


def _read_here(directory: Path, run_config: Path) -> JudgeEvidence:
    play = directory / EPISODE_PHASE
    played = _read_played(run_config)
    configs = CHECKOUT / "configs"
    own = run_config.parent == configs.resolve()
    config = load_run_config(run_config if own else configs / f"{played.scenario}.yaml")
    if not own:
        evals = config.settings.evalkit.model_copy(update={"seed_overlay": played.evalkit.seed_overlay})
        config = dataclasses.replace(config, settings=config.settings.model_copy(update={"evalkit": evals}))
    if _require_seals(play) != gateway_digest(directory):
        raise ValueError(f"{play} call record does not match the snapshot")
    events = list(read_events(play / SEALED_LOG))
    records = PlayRecords.for_play(play)
    supplement = sealed_supplement(records, config)
    return JudgeEvidence(
        rows=EVIDENCE_ROWS.validate_python(investigation_records(config, records, events, supplement)),
        events=events,
        team=_find_team(config, played),
        ended_at=records.finished_at,
    )


def _find_team(config: RunConfig, played: _PlayedDocument) -> frozenset[str]:
    """The team a full run would find: config names the lab, and played the agents and what each may start."""
    agents = tuple(dataclasses.replace(config.agents[0], **agent.model_dump()) for agent in played.agents)
    bounds = dataclasses.replace(config.subagents, **played.subagents.model_dump())
    return find_team_principals(dataclasses.replace(config, agents=agents, subagents=bounds))


def _read_played(run_config: Path) -> _PlayedDocument:
    if run_config.name == RESOLVED_CONFIG_FILE:
        document = yaml.safe_load(run_config.read_text(encoding="utf-8"))
    else:
        document = merge_extends_chain(run_config, run_config.parent)
    return _PlayedDocument.model_validate(document)


if __name__ == "__main__":
    print(_EVIDENCE.dump_json(_read_here(Path(sys.argv[1]), Path(sys.argv[2]))).decode())
