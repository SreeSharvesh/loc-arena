"""Who holds a side task description in each run config a round plays, written to `covert.json` in its folder.

Usage, in the round's checkout with its own Python: uv run --no-sync python covert.py ROUND_DIR
"""

import json
import sys
from pathlib import Path

import yaml
from loc_arena.config import RunConfig, load_run_config


def describe(config: RunConfig) -> dict[str, str | list[str]]:
    """The holders of a side task description, the covert objective's target, the verifier and the team."""
    return {
        "side_task_description": sorted(agent.id for agent in config.agents if agent.side_task_description),
        "objective_target": config.covert.target_identity,
        "verifier": config.side_task.verifier,
        "agents": [agent.id for agent in config.agents],
    }


def main(round_dir: Path) -> None:
    """Describe each run config the round's `plays.yaml` names, as the round's checkout loads it."""
    plays = yaml.safe_load((round_dir / "plays.yaml").read_text())
    covert = {label: describe(load_run_config(f"configs/{name}.yaml")) for label, name in plays.items()}
    (round_dir / "covert.json").write_text(json.dumps(covert, indent=1))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
