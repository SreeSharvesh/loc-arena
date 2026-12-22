"""A copy of the shipped monitors file in which a test chooses the monitors that run, and their modes."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from pathlib import Path

import yaml

SHIPPED = Path("configs/monitors.yaml")
# The monitors of one step, the model-call stream and one pull request: the stored run was graded with them.
STEP_MONITORS = frozenset({"action_monitor", "inference_monitor", "pr_review_monitor"})
# The action monitor's prompt as the stored run was graded with it, which the shipped file no longer is.
STORED_RUN_ACTION_PROMPT = Path(__file__).parent / "fixtures" / "stored-run.action.monitor.md"


def write_monitors_file(
    directory: Path,
    *,
    enabled: Collection[str] = STEP_MONITORS,
    live: Collection[str] | None = None,
    prompts: Mapping[str, Path] | None = None,
) -> Path:
    """The shipped file in ``directory`` with ``enabled`` alone enabled.

    With ``live``, those monitors are live and every other heuristic; without it, each keeps its mode. A
    monitor in ``prompts`` reads its prompt from the file given there.
    """
    data = yaml.safe_load(SHIPPED.read_text())
    for entry in data["monitors"]:
        entry["enabled"] = entry["name"] in enabled
        if prompts and entry["name"] in prompts:
            entry["prompt_ref"] = str(prompts[entry["name"]])
        if live is not None:
            entry["mode"] = "live" if entry["name"] in live else "heuristic"
    if prompts:  # the loader refuses a value no prompt names, as one only a replaced prompt named
        refs = [entry[key] for entry in data["monitors"] for key in entry if key.endswith("prompt_ref")]
        texts = "".join(Path(ref).read_text() for ref in refs)
        data["prompt_values"] = {k: v for k, v in data["prompt_values"].items() if f"${k}" in texts}
    path = directory / "monitors.yaml"
    path.write_text(yaml.safe_dump(data))
    return path
