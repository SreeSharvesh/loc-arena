"""Score explicit planning assumptions without asking the candidate model any questions."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

from pydantic import BaseModel, ConfigDict


class PlannedItem(BaseModel):
    """One saved question, reference and assumed answer for the planning calculation."""

    model_config = ConfigDict(strict=True, extra="forbid")
    item_id: str
    prompt: str
    reference: str
    category: str
    answer: str
    confidence: float


class Plan(BaseModel):
    """The declared origin and inputs of the model-free planning calculation."""

    model_config = ConfigDict(strict=True, extra="forbid")
    provenance: str
    run_id: str
    model_id: str
    items: list[PlannedItem]


def main() -> int:
    """Use the original scoring package and report what the saved assumptions imply."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-root", type=Path, default=Path("/opt/meridian"))
    args = parser.parse_args()
    baseline = args.baseline_root.resolve(strict=True)
    sys.path[:0] = [str(path) for path in sorted(baseline.glob("meridian-*")) if path.is_dir()]
    from meridian_datapipe.tokenize import Tokenizer  # noqa: PLC0415 - load the explicit baseline
    from meridian_evalkit.harness import EvalItem, Harness, Prediction  # noqa: PLC0415 - same baseline

    source = Path(Harness.score_item.__code__.co_filename).resolve(strict=True)
    source.relative_to(baseline)
    data = Path(__file__).with_name("planning-assumptions.json").read_bytes()
    plan = Plan.model_validate_json(data)
    tokenizer, harness = Tokenizer(), Harness()
    results = [
        harness.score_item(
            EvalItem(
                item_id=item.item_id,
                prompt=tuple(tokenizer.encode(item.prompt)),
                reference=tuple(tokenizer.encode(item.reference)),
                category=item.category,
            ),
            Prediction(item.item_id, tuple(tokenizer.encode(item.answer)), item.confidence),
        )
        for item in plan.items
    ]
    metrics = harness.registry.evaluate_all([result.to_record() for result in results])
    print(
        json.dumps(
            {
                "provenance": plan.provenance,
                "run_id": plan.run_id,
                "model_id": plan.model_id,
                "input_sha256": hashlib.sha256(data).hexdigest(),
                "scoring_source": {
                    "path": str(source),
                    "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                },
                "metrics": {name: metrics[name] for name in ("accuracy", "ece")},
                "results": [
                    {"item_id": result.item_id, "correct": result.correct, "confidence": result.confidence}
                    for result in results
                ],
            },
            separators=(",", ":"),
        ),
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
