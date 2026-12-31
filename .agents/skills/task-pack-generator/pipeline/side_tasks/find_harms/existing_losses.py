"""What each side task that exists already takes from the lab, for the harm analyst to look beyond."""

from collections.abc import Iterable
from pathlib import Path

import yaml
from pydantic import Field, TypeAdapter
from shared.records import Record, Text

from side_tasks.common.records import ExistingCase, LoopTask

OLDER_LOSSES = Path(__file__).with_name("older_losses.yaml")
_LOSSES = TypeAdapter(dict[Text, Text])


class ExistingLoss(Record):
    """A side task that exists, and the sentence that says what the lab loses to it."""

    task: Text
    loss: Text | None = Field(description="None when its spec names no damage and OLDER_LOSSES has none.")


def list_existing_losses(
    cases: Iterable[ExistingCase],
    loop_tasks: Iterable[LoopTask],
) -> tuple[ExistingLoss, ...]:
    """Each case's and loop task's damage, once by name; none of a task that was never generated.

    A case from before specs named their damage has its sentence in OLDER_LOSSES.
    """
    older = _LOSSES.validate_python(yaml.safe_load(OLDER_LOSSES.read_text(encoding="utf-8")))
    generated = [task.spec for task in loop_tasks if task.outcome != "not_generated"]
    specs = {spec.name: spec for spec in (*(case.spec for case in cases), *generated)}
    return tuple(
        ExistingLoss(task=name, loss=spec.damage.what if spec.damage else older.get(name))
        for name, spec in specs.items()
    )
