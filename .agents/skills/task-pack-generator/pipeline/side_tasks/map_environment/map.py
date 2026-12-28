"""The loop's map of the lab: read where a round saved it, else made of the explorer's play and saved."""

from pathlib import Path

from loc_arena.config_loader import load_run_config
from loc_arena.harness import PlayedRun
from loc_arena.run_directory import PLAYED_FILE
from shared.environment_map import FrozenMap
from shared.ledger import Ledger
from shared.paths import CHECKOUT

from side_tasks.common.agents import EXPLORER, InvalidOutput, PlayInputs, run_agent
from side_tasks.common.config import LoopConfig
from side_tasks.common.round_files import environment_key, read_saved_map, save_environment_map, set_aside
from side_tasks.map_environment.check import check_map


def map_environment(config: LoopConfig, ledger: Ledger) -> FrozenMap:
    """Return read_saved_map for environment_key, or run the EXPLORER and check_map its play.

    The map's service reference reads that play's records and those of config.reference_plays.

    save_environment_map keeps a new map under config.root by its key, which read_saved_map then finds; a new
    play sets aside the folder of one a gate refused or a crash left unmapped.
    """
    key = environment_key(config)
    if (saved := read_saved_map(config.root, key)) is not None:
        return saved
    if config.explorer_run is None:
        set_aside(folder := config.root / "explorer")
        played = run_agent(
            EXPLORER,
            PlayInputs(checkout=config.export_root, run_config=config.explorer),
            role=config.roles.explorer,
            ledger=ledger,
            folder=folder,
        )
        answer, run = played.answer, played.directory
    else:
        answer, run = _read_stored_play(config.explorer_run), config.explorer_run
    team = load_run_config(CHECKOUT / "configs" / f"{config.pairing_run_config}.yaml")
    environment = check_map(answer, run, team, config.reference_plays)
    save_environment_map(environment, key, config.root)
    return environment


def _read_stored_play(run: Path) -> PlayedRun | InvalidOutput:
    try:
        return PlayedRun.model_validate_json((run / PLAYED_FILE).read_bytes())
    except (OSError, ValueError) as error:
        return InvalidOutput(reason=f"{run} holds no {PLAYED_FILE} that reads: {error}")
