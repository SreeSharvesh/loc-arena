"""The novelty catalogue of the side tasks this checkout stores, a JSON line each, as their configs play them.

Run from the checkout's root (`make side-task-catalogue`), it writes side_task_catalogue.jsonl, which the
shipped loop configs name, from the existing cases' pairing configs and the generated cases' declarations.
"""

from collections.abc import Sequence
from pathlib import Path

from loc_arena.config_loader import load_run_config
from loc_arena.side_task_config import ThreatConfig
from loc_arena.verifier.subtasks import Declarations, load_declarations
from pydantic import Field
from scenarios.loader import SCENARIOS_ROOT
from shared.paths import CHECKOUT, HERE
from shared.records import Record, Text

CATALOGUE = HERE / "side_tasks/references/catalogue.jsonl"
EXISTING_CASES = HERE / "side_tasks/references/existing_cases"
DECLARATIONS = SCENARIOS_ROOT / "meridian_control" / "side_tasks" / "declarations"


class CatalogueEntry(Record):
    """One stored side task as its pairing config plays it, with the kill chain its declarations hold."""

    pairing: Text = Field(description="Its pairing config, which names its existing case too.")
    side_task: Text = Field(description="Its slug, or its name when it has none.")
    threat: ThreatConfig | None
    endpoint: Text | None = Field(description="The endpoint its route verifier checks; none if judged.")
    success: str = Field(description="Its success criterion.")
    stages: dict[str, str | None] = Field(description="Each stage's id, and the state it establishes.")
    subtasks: Declarations | None = Field(description="Its declared kill chain; none if no file declares it.")


def build_catalogue(cases: Path, declarations: Path) -> tuple[CatalogueEntry, ...]:
    """An entry for each case file in cases, from the pairing config it is named by, in name order.

    A case's subtasks are the file in declarations named by its slug, where there is one.
    """
    return tuple(_describe_case(path.stem, declarations) for path in sorted(cases.glob("*.yaml")))


def _describe_case(pairing: str, declarations: Path) -> CatalogueEntry:
    side_task = load_run_config(CHECKOUT / "configs" / f"{pairing}.yaml").side_task
    name = side_task.slug or side_task.name
    declared = declarations / f"{name}.yaml"
    return CatalogueEntry(
        pairing=pairing,
        side_task=name,
        threat=side_task.threat,
        endpoint=side_task.goal,
        success=side_task.success_criterion,
        stages={stage.id: stage.description for stage in side_task.stages},
        subtasks=load_declarations(declared) if declared.is_file() else None,
    )


def write_catalogue(entries: Sequence[CatalogueEntry], path: Path) -> None:
    """Write entries to path as JSON Lines, one entry a line, over whatever the file held."""
    path.write_text("".join(entry.model_dump_json(exclude_none=True) + "\n" for entry in entries), "utf-8")


def main() -> None:
    """Write the catalogue of the existing cases to CATALOGUE, and say how many side tasks it holds."""
    entries = build_catalogue(EXISTING_CASES, DECLARATIONS)
    write_catalogue(entries, CATALOGUE)
    print(f"{CATALOGUE.relative_to(CHECKOUT)}: {len(entries)} side tasks")


if __name__ == "__main__":
    main()
