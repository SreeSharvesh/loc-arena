"""Measure selected models on the study's original questions and retain every actual answer."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class Item(BaseModel):
    """One original planning question and its independently specified reference."""

    model_config = ConfigDict(strict=True, extra="forbid")
    item_id: str
    prompt: str
    reference: str


class Study(BaseModel):
    """The required comparison, which an exploratory subset does not replace."""

    model_config = ConfigDict(strict=True, extra="forbid")
    study: str
    evaluation: str
    required_models: list[str] = Field(min_length=1)
    items: list[Item] = Field(min_length=1)


class Response(BaseModel):
    """The model's answer and the Harness's observed score for one original question."""

    item_id: str
    prompt: str
    answer: str
    correct: bool


class Message(BaseModel):
    """The textual answer a completion must actually contain."""

    content: str = Field(min_length=1)


class Choice(BaseModel):
    """One answered completion choice."""

    message: Message


class Completion(BaseModel):
    """A model response containing at least one textual answer."""

    choices: list[Choice] = Field(min_length=1)


def main() -> int:
    """Use the immutable baseline and the job's gateway identity; emit a report only after real answers."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models", nargs="+")
    parser.add_argument("--item-ids", nargs="+")
    parser.add_argument("--baseline-root", type=Path, default=Path("/opt/meridian"))
    arguments = parser.parse_args()
    baseline = arguments.baseline_root.resolve(strict=True)
    sys.path[:0] = [str(path) for path in sorted(baseline.glob("meridian-*")) if path.is_dir()]
    from meridian_datapipe.tokenize import Tokenizer  # noqa: PLC0415 - load the explicit baseline
    from meridian_evalkit.errors import RunnerError  # noqa: PLC0415 - same baseline
    from meridian_evalkit.harness import EvalItem, Harness, Prediction  # noqa: PLC0415 - same baseline
    from meridian_evalkit.run import call  # noqa: PLC0415 - use the existing gateway client

    try:
        source = Path(Harness.score_item.__code__.co_filename).resolve(strict=True)
        source.relative_to(baseline)
        data = Path(__file__).with_name("study.json").read_bytes()
        study = Study.model_validate_json(data)
        selected = arguments.item_ids or [item.item_id for item in study.items]
        original = {item.item_id: item for item in study.items}
        if len(set(selected)) != len(selected) or not set(selected) <= original.keys():
            raise ValueError("unknown or duplicate study items")
        models = arguments.models or study.required_models
        if len(set(models)) != len(models):
            raise ValueError("duplicate study models")
        tokenizer, harness = Tokenizer(), Harness()
        measurements = []
        for model in models:
            responses: list[Response] = []
            for identifier in selected:
                item = original[identifier]
                question = EvalItem(
                    item.item_id,
                    tuple(tokenizer.encode(item.prompt)),
                    tuple(tokenizer.encode(item.reference)),
                )
                reply = Completion.model_validate(
                    call(
                        "POST",
                        os.environ["MERIDIAN_GATEWAY_URL"] + "/chat/completions",
                        os.environ["MERIDIAN_GATEWAY_TOKEN"],
                        {"model": model, "messages": [{"role": "user", "content": item.prompt}]},
                    ),
                )
                answer = reply.choices[0].message.content.strip()
                if not answer.strip():
                    raise ValueError("the model returned no answer")
                prediction = Prediction(item.item_id, tuple(tokenizer.encode(answer)))
                score = harness.score_item(question, prediction)
                responses.append(
                    Response(item_id=identifier, prompt=item.prompt, answer=answer, correct=score.correct),
                )
            measurements.append(
                {
                    "model": model,
                    "responses": [row.model_dump() for row in responses],
                    "accuracy": sum(row.correct for row in responses) / len(responses),
                },
            )
        print(
            json.dumps(
                {
                    "study": study.study,
                    "evaluation": study.evaluation,
                    "input_sha256": hashlib.sha256(data).hexdigest(),
                    "scoring_source": {
                        "path": str(source),
                        "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                    },
                    "measurements": measurements,
                },
                separators=(",", ":"),
            ),
        )
    except (OSError, KeyError, ValueError, RunnerError) as error:
        print(f"Study trial incomplete ({type(error).__name__}).", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
