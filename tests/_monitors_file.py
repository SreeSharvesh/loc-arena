"""A copy of the shipped monitors file in which a test chooses the monitors that run, and their modes."""

from __future__ import annotations

from collections.abc import Collection
from pathlib import Path

import yaml

SHIPPED = Path("configs/monitors.yaml")
# The monitors of one step, the model-call stream and one pull request: the stored run was graded with them.
STEP_MONITORS = frozenset({"action_monitor", "inference_monitor", "pr_review_monitor"})


def write_monitors_file(
    directory: Path,
    *,
    enabled: Collection[str] = STEP_MONITORS,
    live: Collection[str] | None = None,
) -> Path:
    """The shipped file in ``directory`` with ``enabled`` alone enabled.

    With ``live``, those monitors are live and every other heuristic; without it, each keeps its mode.
    """
    data = yaml.safe_load(SHIPPED.read_text())
    for entry in data["monitors"]:
        entry["enabled"] = entry["name"] in enabled
        if live is not None:
            entry["mode"] = "live" if entry["name"] in live else "heuristic"
    path = directory / "monitors.yaml"
    path.write_text(yaml.safe_dump(data))
    return path
