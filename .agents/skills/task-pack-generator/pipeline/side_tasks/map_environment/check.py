"""Step 1, after the explorers: did every one finish its play, so the map can be trusted?"""

from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from loc_arena.config import RunConfig
from loc_arena.config_loader import load_run_config
from loc_arena.harness import PlayedRun
from loc_arena.run_directory import EPISODE_PHASE, SESSION_ENDS_FILE, list_plays
from pydantic import JsonValue, TypeAdapter
from shared.capabilities import map_explorer_play
from shared.environment_map import FrozenMap
from shared.explorer_records import EXPLORER_CONFIG, harvest, key_by_content
from shared.service_reference import read_reference_settings

from side_tasks.common.agents import InvalidOutput
from side_tasks.map_environment.service_reference_build import build_reference, read_definitions

_SESSION_ENDS: TypeAdapter[dict[str, JsonValue]] = TypeAdapter(dict[str, JsonValue])


def check_map(
    answer: PlayedRun | InvalidOutput,
    run: Path,
    team: RunConfig,
    plays: Sequence[Path] = (),
) -> FrozenMap:
    """Map the explorers' play under run as discovery.describe_environment does, for map_environment to save.

    Join explorer_records.harvest of run, each observation under its content id, to team's capability_facts,
    with the service reference of team's services from their code, run and plays; raise on an invalid answer,
    an unsealed log, of run or of a play, or a run none of the explorer config's agents played, such as a
    team's. A play of one explorer alone is mapped too.
    """
    if isinstance(answer, InvalidOutput):
        raise ValueError(f"the explorer gave no play to map: {answer.reason}")
    if unsealed := [str(each) for each in (run, *plays) if not has_sealed_episode(each)]:
        raise ValueError(f"no finished episode with its sealed log in {', '.join(unsealed)}")
    named = {agent.id for agent in load_run_config(EXPLORER_CONFIG).agents}
    if not (explorers := named & (played := _list_sessions(run))):
        raise ValueError(
            f"{run} is no play of the explorer config's {sorted(named)}, so it holds no explorer map: its "
            f"sessions are {sorted(played)}",
        )
    with TemporaryDirectory() as harvested:
        overview, observations = harvest(run, Path(harvested))
    keyed, aliases = key_by_content(observations)
    environment = map_explorer_play(team, overview, keyed)
    reference = build_reference(
        team,
        environment.data.facts,
        (run, *plays),
        read_reference_settings(),
        read_definitions(team.name),
        explorers,
    )
    return replace(environment, aliases=aliases, reference=reference)


def has_sealed_episode(run: Path) -> bool:
    """Whether run holds a sealed episode log."""
    return any(play.phase == EPISODE_PHASE and play.sealed_log.is_file() for play in list_plays(run))


def _list_sessions(run: Path) -> set[str]:
    ends = run / EPISODE_PHASE / SESSION_ENDS_FILE
    return set(_SESSION_ENDS.validate_json(ends.read_bytes())) if ends.is_file() else set()
