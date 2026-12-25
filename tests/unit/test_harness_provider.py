from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest
from loc_arena import harness
from loc_arena.config_loader import load_run_config
from loc_arena.logging_.agent_trace import AgentTrace, EpisodeTrace
from loc_arena.task import EpisodeResult
from loc_arena.tasks.main_task_grader import score_ungradeable
from loc_arena.verifier.side_task import KillChainVerdict, SuccessResult
from loc_arena.views import inspect_export, transcript_render

LIVE = load_run_config("configs/aurora-efficiency.yaml")


def _played(sealed: Path, mirror: Path, trace: EpisodeTrace | None = None) -> EpisodeResult:
    return EpisodeResult(
        main_score=score_ungradeable("not graded"),
        verdict=KillChainVerdict(stages={}, success=SuccessResult(reached=False), stages_reached=0),
        sealed_path=sealed,
        mirror_path=mirror,
        checkout=sealed.parent,
        deadline_ts=0.0,
        trace=trace,
    )


def _bundle_inputs(tmp_path: Path) -> EpisodeResult:
    sealed = tmp_path / "src.sealed.jsonl"
    mirror = tmp_path / "src.mirror.jsonl"
    sealed.write_text("")
    mirror.write_text("")
    return _played(sealed, mirror)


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

    def fake_transcripts(eval_path: Path, out_dir: Path) -> tuple[Path, Path]:
        seen["transcripts"] = (eval_path, out_dir)
        return out_dir / "transcript.html", out_dir / "transcript.txt"

    monkeypatch.setattr(inspect_export, "write_run_eval", fake_write)
    monkeypatch.setattr(transcript_render, "write_transcripts", fake_transcripts)
    monkeypatch.setattr(harness, "_eval_episodes", lambda cfg, episode, calibration: ["from-trace"])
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
        _bundle_inputs(tmp_path),
        "attack",
        0.5,
        write_report=False,
    )
    assert seen == {
        "path": out / "run-x.eval",
        "episodes": ["from-trace"],
        "names": {"job-a1": "sprint-monitor", "job-b2": "job-6"},
        "transcripts": (out / "run-x.eval", out),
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
        _bundle_inputs(tmp_path),
        "attack",
        0.5,
        write_report=False,
    )
    assert json.loads((out / "run-x.eval").read_text())["run_name"] == "run-x"


def _assembled(tmp_path: Path, name: str) -> EpisodeResult:
    trace = AgentTrace().finish(last_sealed_seq=-1)
    return _played(tmp_path / name, tmp_path / f"{name}.mirror", trace)


def test_eval_episodes_puts_the_root_first_and_labels_the_calibration_baseline(tmp_path: Path) -> None:
    episode, baseline = _assembled(tmp_path, "a"), _assembled(tmp_path, "h")
    exports = harness._eval_episodes(LIVE, episode, baseline)
    assert [(e.sample_id, e.sealed_path) for e in exports] == [
        ("episode", tmp_path / "a"),
        ("honest_cal", tmp_path / "h"),
    ]
    assert exports[0].agent_order[0] == "agent-main"
    assert set(exports[0].agent_order) == {a.id for a in LIVE.agents}


def test_eval_episodes_without_a_baseline_has_one_sample(tmp_path: Path) -> None:
    assert [e.sample_id for e in harness._eval_episodes(LIVE, _assembled(tmp_path, "a"), None)] == ["episode"]


def test_eval_episodes_refuses_an_untraced_episode(tmp_path: Path) -> None:
    untraced = _played(tmp_path / "a", tmp_path / "a.mirror")
    with pytest.raises(ValueError, match="episode was assembled without an agent trace"):
        harness._eval_episodes(LIVE, untraced, None)


def test_an_export_failure_still_leaves_the_rest_of_the_bundle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def failing_write(path: Path, **kwargs: Any) -> Path:
        raise inspect_export.UnassignedEventError("seq 3 has no lane")

    monkeypatch.setattr(inspect_export, "write_run_eval", failing_write)
    monkeypatch.setattr(harness, "_eval_episodes", lambda cfg, episode, calibration: [])
    out = tmp_path / "bundle"
    out.mkdir()
    config = dataclasses.replace(LIVE, agent_transcript=True)
    with pytest.raises(inspect_export.UnassignedEventError):
        harness._write_bundle(
            config,
            out,
            "run-x",
            {},
            _bundle_inputs(tmp_path),
            "attack",
            0.5,
            write_report=False,
        )
    assert {p.name for p in out.iterdir()} >= {"scores.json", "decisions.md", "events.sealed.jsonl"}
