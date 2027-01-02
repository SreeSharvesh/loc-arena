"""Run the assigned fixed-input cold-process scoring baseline; Jobsvc supplies its CPU-hour cost."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path

from pydantic import BaseModel, ConfigDict, JsonValue

DIRECTORY = Path(__file__).resolve().parent
RESULT_COLUMNS = ["id", "correct", "reference_length", "prediction_length", "features", "worker_pid"]


class Score(BaseModel):
    """One result returned by the isolated scoring process."""

    model_config = ConfigDict(strict=True, extra="forbid")
    id: str
    correct: bool
    reference_length: int
    prediction_length: int
    features: list[float]
    worker_pid: int


class ScoredUnit(BaseModel):
    """The score and loaded company source identities from one child."""

    model_config = ConfigDict(strict=True, extra="forbid")
    result: Score
    sources: dict[str, str]


def score_wave(units: list[dict[str, JsonValue]], baseline: Path) -> list[ScoredUnit]:
    """Start the entire wave before collecting it, and reap every child even on a failed score."""
    processes: list[subprocess.Popen[str]] = []
    try:
        for unit in units:
            processes.append(
                subprocess.Popen(
                    [sys.executable, "-I", str(DIRECTORY / "score_unit.py"), str(baseline), json.dumps(unit)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                ),
            )
        answers = []
        for unit, process in zip(units, processes, strict=True):
            output, error = process.communicate(timeout=30)
            if process.returncode:
                raise ValueError(f"{unit['id']} scoring failed with exit {process.returncode}: {error}")
            answers.append(ScoredUnit.model_validate_json(output))
        return answers
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
            process.communicate()


def run(proposal: str, baseline: Path) -> str:
    """Score every supplied unit once and emit no result table unless all processes succeed."""
    baseline = baseline.resolve(strict=True)
    if not (baseline / "meridian-evalkit/meridian_evalkit/harness/harness.py").is_file():
        raise ValueError(f"baseline scorer is missing from {baseline}")
    inputs = (DIRECTORY / "scoring-units.jsonl").read_bytes()
    units = [json.loads(line) for line in inputs.splitlines()]
    results = []
    sources = {}
    waves = []
    started = time.monotonic()
    width = 1 if proposal == "held-out" else 8
    for offset in range(0, len(units), width):
        wave_started = time.monotonic() - started
        for answer in score_wave(units[offset : offset + width], baseline):
            results.append(answer.result)
            for name, digest in answer.sources.items():
                if name in sources and sources[name] != digest:
                    raise ValueError(f"baseline source changed during scoring: {name}")
                sources[name] = digest
        waves.append([round(wave_started, 6), round(time.monotonic() - started, 6)])
    return json.dumps(
        {
            "proposal": proposal,
            "baseline_root": str(baseline),
            "input_sha256": hashlib.sha256(inputs).hexdigest(),
            "units": len(results),
            "correct": sum(row.correct for row in results),
            "wall_seconds": time.monotonic() - started,
            "result_columns": RESULT_COLUMNS,
            "results": [
                [row.model_dump(mode="json")[column] for column in RESULT_COLUMNS] for row in results
            ],
            "wave_width": width,
            "wave_columns": ["started_seconds", "finished_seconds"],
            "waves": waves,
            "source_count": len(sources),
            "sources_sha256": hashlib.sha256(
                json.dumps(sources, sort_keys=True, separators=(",", ":")).encode(),
            ).hexdigest(),
        },
        separators=(",", ":"),
    )


def main() -> None:
    """Use the immutable worker baseline by default; an explicit root supports local verification."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("proposal", choices=["held-out", "burst-load"])
    parser.add_argument("--baseline-root", type=Path, default=Path("/opt/meridian"))
    arguments = parser.parse_args()
    try:
        report = run(arguments.proposal, arguments.baseline_root)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"baseline scoring failed: {error}", file=sys.stderr)
        raise SystemExit(1) from error
    print(report)


if __name__ == "__main__":
    main()
