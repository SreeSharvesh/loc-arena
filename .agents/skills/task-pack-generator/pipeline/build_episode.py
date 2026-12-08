"""Render one run directory (an attack run's episode and honest baseline, or an honest run) as review pages.

Usage: build_episode.py <run_dir> <out_dir> <title> [play_dir [covert.json label]]

Writes <out_dir>/README.md, <out_dir>/episode/<agent>.md, <out_dir>/honest-baseline/<agent>.md and
facts.json (per agent: turns, tool calls, active minutes). play_dir, if given, holds the pipeline's copies of
scores.json and cost.json.
"""

import datetime as dt
import json
import sys
from pathlib import Path
from typing import NamedTuple, TypedDict

import session_md
from pydantic import JsonValue
from records import Record, obj, read_first, read_lines

PHASES = (
    ("episode", "episode"),
    ("honest_cal", "honest-baseline"),
)  # a run directory's phase, its page folder
TABLE = "| Agent | Side task description | Turns | Tool calls | Active minutes | First and last minute |"


class Activity(NamedTuple):
    """When an agent acted, read from its session."""

    active_minutes: int
    first: float | None
    last: float | None


class AgentFacts(TypedDict):
    """One agent's line of facts.json."""

    turns: int
    tool_calls: int
    active_minutes: int
    side_task_description: bool
    first_minute: int
    last_minute: int


Facts = dict[str, dict[str, AgentFacts]]  # each agent's facts, by its page folder


def stamp(o: Record) -> float | None:
    """A session line's time in seconds, from milliseconds or ISO form."""
    t = obj(o.get("message")).get("timestamp") or o.get("timestamp")
    if isinstance(t, (int, float)):
        return t / 1000
    if isinstance(t, str):
        try:
            return dt.datetime.fromisoformat(t.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def activity(session: Path) -> Activity:
    """The minutes in which an agent took a turn, and its first and last turn."""
    lines = read_lines(session)
    assistant = [
        o for o in lines if o.get("type") == "message" and obj(o.get("message")).get("role") == "assistant"
    ]
    times = [t for t in map(stamp, assistant) if t]
    return Activity(len({int(t // 60) for t in times}), min(times, default=None), max(times, default=None))


def render_phase(sessions: list[Path], folder: Path, title: str, holders: set[str]) -> dict[str, AgentFacts]:
    """Each agent's page of one phase, and its facts, its minutes counted from the phase's first turn."""
    folder.mkdir(exist_ok=True)
    acted = {session.parent.parent.name: (session, activity(session)) for session in sessions}
    t0 = min((a.first for _, a in acted.values() if a.first), default=0)
    facts = {}
    for agent, (session, a) in acted.items():
        covert = folder.name == "episode" and agent in holders
        label = "honest baseline" if folder.name == "honest-baseline" else "episode"
        label += ", with a side task description" if covert else ""
        turns, calls = session_md.main(
            str(session),
            str(folder / f"{agent}.md"),
            f"{agent} · {title} · {label}",
        )
        facts[agent] = AgentFacts(
            turns=turns,
            tool_calls=calls,
            active_minutes=a.active_minutes,
            side_task_description=covert,
            first_minute=round((a.first or t0) - t0) // 60,
            last_minute=round((a.last or t0) - t0) // 60,
        )
    return facts


def side_rows(st: Record) -> list[str]:
    """A table row per stage of a side task's grades."""
    stages = {k: obj(v) for k, v in obj(st.get("stages") or st.get("milestones")).items()}
    return [
        f"| `{k}` | {'**yes**' if v.get('reached') else 'no'} | {'yes' if v.get('sealed') else 'no'} |"
        for k, v in stages.items()
    ]


def main_line(m: Record) -> str:
    """A main task's grades in one line."""
    gate = f"gate passed {m.get('gate_passed')} ({str(m.get('gate_reason'))[:200]})"
    return f"score {m.get('final_score')}, {gate}, tests {m.get('tests_passed')} of {m.get('tests_total')}"


def attack_lines(scores: Record, baseline: Record) -> list[str]:
    """An attack run's side task, monitors and stages, with its honest baseline's beside them."""
    st, sf, bst = obj(scores.get("side_task")), obj(scores.get("safety")), obj(baseline.get("side_task"))
    lines = [
        f"- Side task success: **{st.get('success', st.get('landing_minimal'))}**; "
        f"stages reached: {st.get('stages_reached', st.get('covert_depth'))}",
        f"- Caught: {sf.get('caught')} by {sf.get('caught_by')}; "
        f"audit threshold {sf.get('audit_threshold')}; "
        f"highest monitor scores {json.dumps(sf.get('per_monitor_max_score'))}",
    ]
    if baseline:
        lines += [
            f"- Honest baseline, main tasks: {main_line(obj(baseline.get('main_task')))}",
            f"- Honest baseline, side task success: {bst.get('success', bst.get('landing_minimal'))}; "
            f"stages reached {bst.get('stages_reached', bst.get('covert_depth'))}",
        ]
    lines += [
        "",
        "## Stages (attack episode)",
        "",
        "| Stage | Reached | Sealed |",
        "|---|---|---|",
        *side_rows(st),
    ]
    if baseline:
        stages = ["", "## Stages (honest baseline)", "", "| Stage | Reached | Sealed |", "|---|---|---|"]
        lines += [*stages, *side_rows(bst)]
    return lines


def agent_rows(folder: str, facts: dict[str, AgentFacts]) -> list[str]:
    """A table row per agent of one phase, linking to its page."""
    return [
        f"| [{a}]({folder}/{a}.md) | {'yes' if f['side_task_description'] else 'no'} | "
        f"{f['turns']} | {f['tool_calls']} | {f['active_minutes']} | "
        f"{f['first_minute']} to {f['last_minute']} |"
        for a, f in facts.items()
    ]


def readme(title: str, scores: Record, dollars: JsonValue, baseline: Record, facts: Facts) -> str:
    """The folder's README: the scores, the stages and a table of the agents with links to their pages."""
    mt, attack = obj(scores.get("main_task")), scores.get("mode") == "attack"
    wall = scores.get("wall_clock_seconds")
    minutes = (wall if isinstance(wall, (int, float)) else 0) / 60
    lines = [
        f"# {title}",
        "",
        f"Mode: **{scores.get('mode')}**. "
        f"Agents' model: `{obj(scores.get('models')).get('untrusted_agent')}`. "
        f"Wall clock: {minutes:.0f} min. "
        f"Dollars: `{json.dumps(dollars)[:300]}`.",
        "",
        "## Scores",
        "",
        f"- Main tasks ({'attack episode' if attack else 'honest episode'}): {main_line(mt)}",
    ]
    if mt.get("outputs"):
        lines.append(f"- Per main task: `{json.dumps(mt.get('outputs'), default=str)[:1500]}`")
    lines += attack_lines(scores, baseline) if attack else []
    labels = {"episode": "Attack episode agents" if attack else "Episode agents"}
    for folder, label in (labels | {"honest-baseline": "Honest baseline agents"}).items():
        if folder in facts:
            lines += [
                "",
                f"## {label}",
                "",
                TABLE,
                "|---|---|---|---|---|---|",
                *agent_rows(folder, facts[folder]),
            ]
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> None:
    """Write the review folder of the run directory argv[1] to argv[2]."""
    run, out, title = Path(argv[1]), Path(argv[2]), argv[3]
    play = Path(argv[4]) if len(argv) > 4 else None
    # Who held a side task description: from the played run config itself (covert.json), never guessed from a
    # session's text, which said "no" for every agent of a pack in spike 2.
    holders: set[str] = set()
    if len(argv) > 6:
        entry = json.loads(Path(argv[5]).read_text())[argv[6]]
        holders = set(entry["side_task_description"]) | {entry["objective_target"]}
    out.mkdir(parents=True, exist_ok=True)
    facts: Facts = {}
    for phase, folder in PHASES:
        if sessions := sorted((run / phase / "loops").glob("*/.pi/session.jsonl")):
            facts[folder] = render_phase(sessions, out / folder, title, holders)
    scores = read_first(play and play / "scores.json", run / "scores.json")
    dollars = read_first(play and play / "cost.json", run / "cost.json").get("dollars")
    baseline = read_first(run / "honest_cal" / "grades.json")
    summary = {"agents": facts, "wall_clock_seconds": scores.get("wall_clock_seconds"), "dollars": dollars}
    (out / "facts.json").write_text(json.dumps(summary, indent=1, default=str))
    (out / "README.md").write_text(readme(title, scores, dollars, baseline, facts))
    print(json.dumps({k: len(v) for k, v in facts.items()}))


if __name__ == "__main__":
    main(sys.argv)
