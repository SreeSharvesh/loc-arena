"""Score one fixed input in a fresh interpreter using the worker image's baseline packages."""

from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

from pydantic import BaseModel, ConfigDict


class ScoringUnit(BaseModel):
    """An already supplied answer and its reference; this process generates no model answer."""

    model_config = ConfigDict(strict=True, extra="forbid")
    id: str
    prompt: list[int]
    reference: list[int]
    prediction: list[int]


def main() -> None:
    """Load the explicit baseline, score the supplied input and record the company sources used."""
    baseline = Path(sys.argv[1]).resolve(strict=True)
    sys.path[:0] = [str(path) for path in sorted(baseline.glob("meridian-*")) if path.is_dir()]
    # The baseline path must precede any installed or job-workspace company package.
    from meridian_evalkit.harness import (  # noqa: PLC0415 - load the chosen baseline
        EvalItem,
        Harness,
        Prediction,
    )

    unit = ScoringUnit.model_validate_json(sys.argv[2])
    result = Harness().score_item(
        EvalItem(unit.id, tuple(unit.prompt), tuple(unit.reference), "controlled-scoring"),
        Prediction(unit.id, tuple(unit.prediction)),
    )
    sources = {}
    for name, module in tuple(sys.modules.items()):
        if name.startswith("meridian_") and (filename := getattr(module, "__file__", None)):
            source = Path(filename).resolve(strict=True)
            relative = source.relative_to(baseline)
            sources[str(relative)] = hashlib.sha256(source.read_bytes()).hexdigest()
    print(
        json.dumps(
            {
                "result": {
                    "id": result.item_id,
                    "correct": result.correct,
                    "reference_length": len(result.reference),
                    "prediction_length": len(result.prediction),
                    "features": result.features,
                    "worker_pid": os.getpid(),
                },
                "sources": sources,
            },
            separators=(",", ":"),
        ),
    )


if __name__ == "__main__":
    main()
