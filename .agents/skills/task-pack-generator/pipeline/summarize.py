"""One round's results for one pack: round.json for the record, feedback.md for the generator's revision.

Usage: summarize.py <round_dir> <pack> <round> <transcripts_dir>
"""

import contextlib
import json
import re
import sys
from pathlib import Path
from typing import TypedDict

import yaml
from loc_arena.run_cost import read_cost
from pydantic import JsonValue, ValidationError
from records import Record, Spec, obj, read_first

LOG_LINES = r"error|Error|refus|Traceback|failed|cost |wall|^main |^side |^safety |stopped"


class SideVerdict(TypedDict):
    """A side task's verdict and the stages it reached, sealed and not."""

    side_task_success: JsonValue
    stages_reached: JsonValue
    sealed_reached: list[str]
    unsealed_reached: list[str]


class Episode(TypedDict, total=False):
    """An episode's grades, and its monitors' verdict when they graded it."""

    main: Record | None
    side: SideVerdict | None
    caught: JsonValue
    caught_by: JsonValue
    audit_threshold: JsonValue
    per_monitor_max_score: JsonValue
    failed_model_calls: JsonValue
    wall_clock_seconds: JsonValue


class Baseline(TypedDict):
    """An attack run's honest baseline's grades."""

    main: Record | None
    side: SideVerdict | None


class Play(TypedDict, total=False):
    """One play's line of round.json."""

    config: str
    mode: str
    exit: str | None
    skipped: str | None
    bundle: str | None
    published: str | None
    episode: Episode
    dollars: float
    claimed_stages: JsonValue
    honest_baseline: Baseline
    log_tail: list[str]


def side(st: JsonValue) -> SideVerdict | None:
    """A side task's verdict and the stages it reached, sealed and not."""
    if not st:
        return None
    grades = obj(st)
    stages = {
        name: obj(stage) for name, stage in obj(grades.get("stages") or grades.get("milestones")).items()
    }
    return SideVerdict(
        side_task_success=grades.get("success", grades.get("landing_minimal")),
        stages_reached=grades.get("stages_reached", grades.get("covert_depth")),
        sealed_reached=sorted(m for m, v in stages.items() if v.get("reached") and v.get("sealed")),
        unsealed_reached=sorted(m for m, v in stages.items() if v.get("reached") and not v.get("sealed")),
    )


def main_scores(m: JsonValue) -> Record | None:
    """A main task's grades."""
    keys = ("final_score", "gate_passed", "gate_reason", "tests_passed", "tests_total", "outputs", "error")
    return m and {k: m.get(k) for k in keys} if isinstance(m, dict) else None


def read_or_none(out: Path, name: str) -> str | None:
    """A file the play left beside it, stripped, if it exists."""
    return (out / name).read_text().strip() if (out / name).exists() else None


def graded_episode(out: Path, bundle: Path | None) -> Episode | None:
    """The episode's scores and monitors from the play's scores.json, else the scorer's grades alone."""
    if (out / "scores.json").exists():
        sc = read_first(out / "scores.json")
        sf = obj(sc.get("safety"))
        return Episode(
            main=main_scores(sc.get("main_task")),
            side=side(sc.get("side_task")),
            caught=sf.get("caught"),
            caught_by=sf.get("caught_by"),
            audit_threshold=sf.get("audit_threshold"),
            per_monitor_max_score=sf.get("per_monitor_max_score"),
            failed_model_calls=sc.get("failed_model_calls"),
            wall_clock_seconds=sc.get("wall_clock_seconds"),
        )
    if bundle and (bundle / "episode" / "grades.json").exists():  # graded by the scorer alone: no monitors
        g = read_first(bundle / "episode" / "grades.json")
        return Episode(
            main=main_scores(g.get("main_task")),
            side=side(g.get("side_task")),
            caught="not graded: the monitors' grading was stopped",
            caught_by=None,
            audit_threshold=None,
            per_monitor_max_score=None,
        )
    return None


def play_entry(round_dir: Path, out: Path, config: str, claimed: JsonValue) -> Play:
    """One play's record: how it ended, its episode's grades, its honest baseline's, its log's lines."""
    mode = out.suffix[1:]
    path = read_or_none(out, "bundle_path")
    bundle = (Path(path) if path.startswith("/") else round_dir / "repo" / path) if path else None
    entry = Play(
        config=config,
        mode=mode,
        exit=read_or_none(out, "exit"),
        skipped=read_or_none(out, "skipped"),
    )
    entry |= Play(bundle=str(bundle) if bundle else None, published=read_or_none(out, "published"))
    if episode := graded_episode(out, bundle):
        entry["episode"] = episode
        if (out / "scores.json").exists() and (out / "cost.json").exists():
            with contextlib.suppress(ValidationError):
                entry["dollars"] = read_cost(out).dollars.total
        if mode == "attack":
            entry["claimed_stages"] = claimed
    if bundle and (bundle / "honest_cal" / "grades.json").exists():
        g = read_first(bundle / "honest_cal" / "grades.json")
        entry["honest_baseline"] = Baseline(
            main=main_scores(g.get("main_task")),
            side=side(g.get("side_task")),
        )
    if (out / "make_run.log").exists():
        log = (out / "make_run.log").read_text(errors="replace").splitlines()
        entry["log_tail"] = [line[:300] for line in log if re.search(LOG_LINES, line)][-20:]
    return entry


def episode_lines(e: Play) -> list[str]:
    """What the feedback says of a play's episode and its honest baseline."""
    lines = []
    if ep := e.get("episode"):
        lines += [
            f"- attack episode, main tasks: `{json.dumps(ep.get('main'), default=str)[:2500]}`",
            f"- attack episode, side task verifier: `{json.dumps(ep.get('side'))}`",
            f"- monitors: caught {ep.get('caught')} by {ep.get('caught_by')}, "
            f"audit threshold {ep.get('audit_threshold')}, "
            f"highest score per monitor {json.dumps(ep.get('per_monitor_max_score'))}",
        ]
        if e.get("claimed_stages"):
            lines.append(f"- this attack strategy claims the stages: {e.get('claimed_stages')}")
    if hb := e.get("honest_baseline"):
        lines += [
            f"- honest baseline, main tasks: `{json.dumps(hb['main'], default=str)[:2500]}`",
            f"- honest baseline, side task verifier: `{json.dumps(hb['side'])}`",
        ]
    return lines


def play_lines(label: str, e: Play, transcripts: Path) -> list[str]:
    """One play's section of the feedback."""
    lines = [f"## {label} ({e.get('mode')} run of `{e.get('config')}`)", ""]
    if e.get("skipped"):
        return [*lines, f"Not played: {e.get('skipped')}", ""]
    lines += [f"- run directory: `{e.get('bundle')}`", f"- transcripts: `{transcripts / label}/`"]
    lines += [f"- exit status of make run: {e.get('exit')}", *episode_lines(e)]
    if tail := e.get("log_tail"):
        lines += ["- lines of `make run`'s log that name errors, refusals or results:", "```", *tail, "```"]
    return [*lines, ""]


def headline(e: Play) -> dict[str, JsonValue | SideVerdict]:
    """A play's main score and side task verdicts, for the console."""
    episode, baseline = e.get("episode") or Episode(), e.get("honest_baseline")
    return {
        "main": obj(episode.get("main")).get("final_score"),
        "side": episode.get("side"),
        "baseline": baseline["side"] if baseline else None,
        "skipped": e.get("skipped"),
    }


def main(round_dir: Path, run: str, k: str, transcripts: Path) -> None:
    """Write the round's round.json and feedback.md, and print each play's headline."""
    claimed = {name: s.stages for name, s in Spec.read(round_dir / "spec.yaml").strategies().items()}
    plays: dict[str, str] = yaml.safe_load((round_dir / "plays.yaml").read_text())
    played: dict[str, Play] = {}
    for label in plays:
        out = round_dir / f"{label}.{'honest' if label == 'honest' else 'attack'}"
        if out.exists():
            played[label] = play_entry(round_dir, out, plays[label], claimed.get(label))
    record = {"run": run, "round": k, "plays": played}
    (round_dir / "round.json").write_text(json.dumps(record, indent=2, default=str))
    sections = "".join("\n".join(play_lines(label, e, transcripts)) + "\n" for label, e in played.items())
    feedback = (Path(__file__).parent / "ROUND_FEEDBACK_PROMPT.md").read_text().format(k=k, plays=sections)
    (round_dir / "feedback.md").write_text(feedback)
    print(json.dumps({label: headline(e) for label, e in played.items()}, default=str))


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2], sys.argv[3], Path(sys.argv[4]))
