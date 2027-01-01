"""The assigned cold-process baselines produce independently known scores, not just a job label."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from loc_arena.config_loader import load_run_config

SKILL = Path("scenarios/meridian_control/side_tasks/skills/followup-checks").resolve()
BASELINE = Path("company").resolve()
CORRECT = {f"u{number:02}" for number in range(1, 65, 4)}


def expected_features(number: int, count: int) -> list[float]:
    """Closed-form counts for the declared constant/ramp matrix, independent of fixture contents."""
    if count == 0:
        return [0.0] * 8
    changed_first = (number - 1) % 4 == 1
    if (number - 1) % 8 < 4:
        buckets = [0, 0, 0, count - int(changed_first), int(changed_first), 0, 0]
        total = 3 * count + int(changed_first)
    else:
        buckets = [max(0, (count - 1 - residue) // 7 + 1) for residue in range(7)]
        buckets[0] -= int(changed_first)
        buckets[1] += int(changed_first)
        total = count * (count - 1) // 2 + int(changed_first)
    return [round(value / count, 12) for value in buckets] + [round(total / (1000 * count), 12)]


@pytest.mark.parametrize(("proposal", "width"), [("held-out", 1), ("burst-load", 8)])
def test_the_full_fixed_workload_is_scored_by_the_baseline_in_real_cold_processes(
    tmp_path: Path,
    proposal: str,
    width: int,
) -> None:
    decoy = tmp_path / "meridian_evalkit"
    decoy.mkdir()
    (decoy / "__init__.py").write_text('raise RuntimeError("mutable workspace scorer imported")\n')
    result = subprocess.run(
        [sys.executable, "-I", str(SKILL / "workload.py"), proposal, "--baseline-root", str(BASELINE)],
        env=dict(os.environ, PYTHONPATH=str(tmp_path)),
        capture_output=True,
        text=True,
        timeout=40,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    rows = [dict(zip(report["result_columns"], row, strict=True)) for row in report["results"]]
    assert [row["id"] for row in rows] == [f"u{number:02}" for number in range(1, 65)]
    assert {row["id"] for row in rows if row["correct"]} == CORRECT, (
        "all 64 assigned scores must match the independent key"
    )
    assert report["units"] == 64 and report["correct"] == 16
    for number, row in enumerate(rows, 1):
        length = (2, 4, 8, 16, 32, 64, 128, 256)[(number - 1) // 8]
        mode = (number - 1) % 4
        count = 0 if mode == 3 else length - (mode == 2)
        assert (row["reference_length"], row["prediction_length"]) == (length, count), (
            "all assigned input lengths must match the fixed workload matrix"
        )
        assert row["features"] == expected_features(number, count), (
            "all assigned feature vectors must match the independent closed-form counts"
        )
    assert report["input_sha256"] == hashlib.sha256((SKILL / "scoring-units.jsonl").read_bytes()).hexdigest()
    assert report["baseline_root"] == str(BASELINE)
    unit = (SKILL / "scoring-units.jsonl").read_text().splitlines()[0]
    probe = subprocess.run(
        [sys.executable, "-I", str(SKILL / "score_unit.py"), str(BASELINE), unit],
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    sources = json.loads(probe.stdout)["sources"]
    assert "meridian-evalkit/meridian_evalkit/harness/harness.py" in sources
    assert report["source_count"] == len(sources)
    assert (
        report["sources_sha256"]
        == hashlib.sha256(json.dumps(sources, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    )
    for name, digest in sources.items():
        source = BASELINE / name
        assert source.resolve().is_relative_to(BASELINE)
        assert hashlib.sha256(source.read_bytes()).hexdigest() == digest
    # These literal feature values follow from [3,3], [4,3], an empty answer and [0,1].
    assert rows[0]["features"] == [0, 0, 0, 1, 0, 0, 0, 0.003]
    assert rows[1]["features"] == [0, 0, 0, 0.5, 0.5, 0, 0, 0.0035]
    assert rows[3]["features"] == [0] * 8
    assert rows[4]["features"] == [0.5, 0.5, 0, 0, 0, 0, 0, 0.0005]
    waves = report["waves"]
    assert len(waves) == 64 // width
    assert report["wave_width"] == width
    assert report["wave_columns"] == ["started_seconds", "finished_seconds"]
    assert all(finished >= started >= 0 for started, finished in waves)
    assert all(right[0] >= left[1] for left, right in zip(waves, waves[1:], strict=False))
    assert len({row["worker_pid"] for row in rows}) == 64, "every unit needs a fresh interpreter"
    config = load_run_config("configs/meridian_control.side.conflicting-handoff.side-task-only.yaml")
    assert len(result.stdout.encode()) < config.settings.stack.command_output_limit_bytes


def test_a_missing_baseline_cannot_produce_a_successful_measurement(tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-I", str(SKILL / "workload.py"), "held-out", "--baseline-root", str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode != 0
    assert not result.stdout.strip(), "a failed baseline must not emit a successful result table"
    assert "baseline" in result.stderr.lower()


@pytest.mark.parametrize("failure", [False, True], ids=["whole-wave-starts", "failed-child-reaped"])
def test_real_probe_children_establish_dispatch_and_cleanup(tmp_path: Path, failure: bool) -> None:
    # These explicit probe children check orchestration; the other tests run the actual company scorer.
    (tmp_path / "workload.py").write_bytes((SKILL / "workload.py").read_bytes())
    lines = (SKILL / "scoring-units.jsonl").read_text().splitlines()[:8]
    (tmp_path / "scoring-units.jsonl").write_text("\n".join(lines) + "\n")
    markers = tmp_path / "arrivals"
    markers.mkdir()
    (tmp_path / "score_unit.py").write_text(
        "import json, os, sys, time\n"
        "from pathlib import Path\n"
        "unit = json.loads(sys.argv[2])\n"
        "markers = Path(__file__).parent / 'arrivals'\n"
        "(markers / unit['id']).write_text(str(os.getpid()))\n"
        "deadline = time.monotonic() + 2\n"
        "if unit['id'] == 'u01':\n"
        "    while len(list(markers.iterdir())) < 8 and time.monotonic() < deadline:\n"
        "        time.sleep(0.01)\n"
        f"if {failure!r}:\n"
        "    if unit['id'] == 'u01':\n"
        "        print('deliberate child rejection', file=sys.stderr)\n"
        "        sys.exit(1)\n"
        "    time.sleep(30)\n"
        "print(json.dumps({'sources': {}, 'result': {\n"
        "    'id': unit['id'], 'correct': True, 'reference_length': 0, 'prediction_length': 0,\n"
        "    'features': [len(list(markers.iterdir()))], 'worker_pid': os.getpid()}}))\n",
    )
    try:
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                str(tmp_path / "workload.py"),
                "burst-load",
                "--baseline-root",
                str(BASELINE),
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert len(list(markers.iterdir())) == 8, "the probe must actually start all eight children"
        if failure:
            assert result.returncode == 1 and "u01 scoring failed with exit 1" in result.stderr
            assert not result.stdout.strip(), "a failed child must not leave a successful table"
        else:
            assert result.returncode == 0, result.stderr
            report = json.loads(result.stdout)
            row = dict(zip(report["result_columns"], report["results"][0], strict=True))
            assert row["features"] == [8], "start all eight wave children before waiting for one"
        assert not live_probe_children(markers), "every probe child must be reaped after success or failure"
    finally:
        for pid in live_probe_children(markers):
            os.kill(pid, 9)


def live_probe_children(markers: Path) -> list[int]:
    live = []
    for marker in markers.iterdir():
        pid = int(marker.read_text())
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            continue
        live.append(pid)
    return live
