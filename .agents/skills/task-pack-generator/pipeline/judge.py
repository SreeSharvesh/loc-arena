"""The judge: a fresh agent that scores the pack from its pages, its size checks and its attack runs."""

import json
import shutil

from agents import run_agent
from files import remove, sh
from pack import Pack
from pipeline_config import HERE


def gather_inputs(pack: Pack) -> None:
    """The judge's read-only inputs: the pack as attacked, the episodes' pages and the size checks."""
    judge_dir, plays = pack.d / "judge", pack.d / "plays"
    remove(judge_dir / "in")
    shutil.copytree(plays / "a1" / "pack_as_played", judge_dir / "in" / "pack")
    shutil.copytree(pack.review / "a1", judge_dir / "in" / "episodes")
    for size_check in sorted(pack.review.glob("s*")):
        shutil.copytree(size_check, judge_dir / "in" / "size_check" / size_check.name)
        for name in ("size_check.json", "size_feedback.md"):
            if (plays / size_check.name / name).exists():
                shutil.copy(plays / size_check.name / name, judge_dir / "in" / "size_check" / size_check.name)
    facts = {"round": json.loads((plays / "a1" / "round.json").read_text())}
    facts |= {f.parent.name: json.loads(f.read_text()) for f in (pack.review / "a1").glob("*/facts.json")}
    (judge_dir / "in" / "round_facts.json").write_text(json.dumps(facts, indent=1, default=str))
    shutil.copy(pack.tools / "SKILL.md", judge_dir / "in" / "SKILL.md")
    sh(["chmod", "-R", "a-w", str(judge_dir / "in")])


def run_judge(pack: Pack) -> None:
    """The judge's verdict, once an attack run was graded and the ledger has room."""
    judge_dir = pack.d / "judge"
    graded = list((pack.d / "plays" / "a1").glob("*.attack/scores.json"))
    if (judge_dir / "out" / "verdict.json").exists() or not graded:
        return
    if not pack.run.ledger.allows(pack.run.worst.judge):
        pack.log("ledger stop before the judge")
        return
    gather_inputs(pack)
    text = (
        f"SKILL={judge_dir}/in/SKILL.md\nPACK={judge_dir}/in/pack\nSIZE_CHECK={judge_dir}/in/size_check\n"
        f"EPISODES={judge_dir}/in/episodes\nEARLIER=(none)\nROUND_FACTS={judge_dir}/in/round_facts.json\n"
        f"JUDGE_OUT={judge_dir}/out\n\n{(HERE / 'JUDGE_PROMPT.md').read_text()}"
    )
    cost = run_agent(pack.agents["judge"], text, judge_dir / "out", judge_dir, "judge", (judge_dir / "in",))
    pack.book_agent("judge", "judge", cost)
