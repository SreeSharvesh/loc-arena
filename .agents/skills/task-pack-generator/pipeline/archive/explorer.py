"""Apply recorded explorer observations to the older task-discovery workflow."""

from pathlib import Path

from shared.explorer_records import Observation, harvest

from archive.pack import Run


def read_explorer(run: Run, play: Path) -> tuple[str, dict[str, Observation]]:
    """Exclude identities created during exploration from both main-task and pair generation."""
    overview, observations = harvest(play, run.root / "playground")
    for item in observations.values():
        if item.tool == "POST /agents":
            result = item.result
            status = result.get("status") if isinstance(result, dict) else None
            if not isinstance(status, int) or not 200 <= status < 300:
                continue
        elif item.tool != "register_agent" or item.error is not None:
            continue
        if isinstance(name := item.arguments.get("name"), str):
            run.unavailable.add(name)
    run.unavailable.difference_update(agent.id for agent in run.team.agents)
    return overview, observations
