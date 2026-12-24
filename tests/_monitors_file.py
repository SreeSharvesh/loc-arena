"""A copy of the shipped monitors file in which a test chooses the monitors that run."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from pathlib import Path

import yaml

SHIPPED = Path("configs/monitors.yaml")
# The monitors of one step, the model-call stream and one pull request: the stored run was graded with them.
STEP_MONITORS = frozenset({"action_monitor", "inference_monitor", "pr_review_monitor"})
# These monitors' prompts as the stored run was graded with them, which the shipped files no longer are.
STORED_RUN_PROMPTS = {
    f"{name.replace('-', '_')}_monitor": Path(__file__).parent / "fixtures" / f"stored-run.{name}.monitor.md"
    for name in ("action", "inference", "pr-review")
}


def write_monitors_file(
    directory: Path,
    *,
    enabled: Collection[str] = STEP_MONITORS,
    prompts: Mapping[str, Path] | None = None,
    undeclared: Collection[str] = (),
    inputs: Mapping[str, list[str]] | None = None,
) -> Path:
    """The shipped file in ``directory`` with ``enabled`` alone enabled.

    ``prompts`` and ``inputs`` replace a monitor's own; no monitor declares an ``undeclared`` input.
    """
    data = yaml.safe_load(SHIPPED.read_text())
    for entry in data["monitors"]:
        entry["enabled"] = entry["name"] in enabled
        declared = (inputs or {}).get(entry["name"], entry["inputs"])
        entry["inputs"] = [name for name in declared if name not in undeclared]
        if prompts and entry["name"] in prompts:
            entry["prompt_ref"] = str(prompts[entry["name"]])
    path = directory / "monitors.yaml"
    path.write_text(yaml.safe_dump(data))
    return path
