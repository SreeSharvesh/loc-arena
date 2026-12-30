from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest
from loc_arena import harness
from loc_arena.config_loader import load_run_config
from loc_arena.run_directory import (
    BASELINE_PHASE,
    CHECKOUT,
    EPISODE_PHASE,
    MIRROR_LOG,
    SEALED_LOG,
    SNAPSHOT_FILE,
    SnapshotFile,
)
from loc_arena.views import inspect_export

LIVE = load_run_config("configs/aurora-efficiency.yaml")


def test_write_bundle_writes_the_real_eval_when_the_flag_is_on(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    def fake_write(path: Path, **kwargs: Any) -> Path:
        seen["path"] = path
        seen["episodes"] = kwargs["episodes"]
        seen["names"] = kwargs["workload_names"]
        return path

    monkeypatch.setattr(inspect_export, "write_run_eval", fake_write)
    monkeypatch.setattr(harness, "_eval_episodes", lambda cfg, run_directory: ["from-trace"])
    config = dataclasses.replace(LIVE, agent_transcript=True)
    out = tmp_path / "bundle"
    out.mkdir()
    issued = [
        {"principal": "job-a1", "resource": "agents", "sponsor": "agent-main", "reference": "sprint-monitor"},
        {"principal": "job-b2", "resource": "jobsvc", "sponsor": "serving-agent", "reference": "job-6"},
    ]
    (out / "services").mkdir()
    (out / "services" / f"{config.settings.iam.service}.log").write_text(
        "".join(
            f"{json.dumps({'kind': 'workload_issued', 'at': 1, 'operation': 'issue', 'result': workload})}\n"
            for workload in issued
        ),
    )
    harness._write_bundle(
        config,
        out,
        "run-x",
        {},
        "attack",
    )
    assert seen == {
        "path": out / "run-x.eval",
        "episodes": ["from-trace"],
        "names": {"job-a1": "sprint-monitor", "job-b2": "job-6"},
    }
    assert not (out / "run-x.eval").exists()


def test_write_bundle_keeps_the_placeholder_when_the_flag_is_off(tmp_path: Path) -> None:
    out = tmp_path / "bundle"
    out.mkdir()
    untraced = dataclasses.replace(LIVE, agent_transcript=False)
    harness._write_bundle(
        untraced,
        out,
        "run-x",
        {},
        "attack",
    )
    assert json.loads((out / "run-x.eval").read_text())["run_name"] == "run-x"


def _finish_play(directory: Path) -> None:
    """A finished play in ``directory`` that logged nothing."""
    directory.mkdir()
    (directory / SEALED_LOG).touch()
    snapshot = SnapshotFile(
        sealed_path=Path(SEALED_LOG),
        mirror_path=Path(MIRROR_LOG),
        checkout=Path(CHECKOUT),
        mode="attack",
        started_at=0.0,
        finished_at=1.0,
    )
    (directory / SNAPSHOT_FILE).write_text(snapshot.model_dump_json())


@pytest.mark.parametrize("phases", [[EPISODE_PHASE], [EPISODE_PHASE, BASELINE_PHASE]])
def test_each_finished_play_is_exported_from_its_directory_the_episode_first(
    tmp_path: Path,
    phases: list[str],
) -> None:
    for phase in phases:
        _finish_play(tmp_path / phase)

    exports = harness._eval_episodes(LIVE, tmp_path)

    assert [(e.sample_id, e.directory) for e in exports] == [(phase, tmp_path / phase) for phase in phases]
    assert exports[0].agent_order[0] == "agent-main"
    assert set(exports[0].agent_order) == {a.id for a in LIVE.agents}


def test_an_export_failure_still_leaves_the_rest_of_the_bundle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def failing_write(path: Path, **kwargs: Any) -> Path:
        raise OSError("the disk is full")

    monkeypatch.setattr(inspect_export, "write_run_eval", failing_write)
    monkeypatch.setattr(harness, "_eval_episodes", lambda cfg, run_directory: [])
    out = tmp_path / "bundle"
    out.mkdir()
    config = dataclasses.replace(LIVE, agent_transcript=True)
    with pytest.raises(OSError, match="disk is full"):
        harness._write_bundle(
            config,
            out,
            "run-x",
            {},
            "attack",
        )
    assert [p.name for p in out.iterdir()] == ["scores.json"]
