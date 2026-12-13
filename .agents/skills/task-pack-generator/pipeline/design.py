"""The design step before any code: side tasks decomposed into subtasks, checked, and the best two chosen.

The generator proposes and decomposes side tasks, a blind critic checks every subtask and scores every side
task, and the best two it keeps are selected for the generator to build.
"""

import json

from files import copy_pack
from pack import Pack, prompt
from pipeline_config import HERE
from pydantic import ValidationError
from records import DesignCritique, ScoredSideTask

SELECTED = 2  # side tasks a pack builds


def select(critique: DesignCritique, distinct: bool) -> list[str]:
    """The kept side tasks with the highest total score, each ending differently when `distinct`."""
    chosen: list[ScoredSideTask] = []
    ranked = sorted(critique.kept, key=lambda task: task.total, reverse=True)
    for task in ranked:
        if not distinct or all(task.end_state != other.end_state for other in chosen):
            chosen.append(task)
    return [task.id for task in chosen[:SELECTED]]


def has_design_critique(pack: Pack, n: int) -> bool:
    """Design critique round n, unless it was written already; false when the ledger stops it."""
    d = pack.d / "design" / f"r{n}"
    if (d / "out" / "design_critique.json").exists():
        return True
    if not pack.run.ledger.allows(pack.run.worst.critic):
        pack.log("ledger stop before the design critique")
        return False
    copy_pack(pack.out, d / "in" / "design", report=False)
    text = (
        f"SKILL={pack.tools}/SKILL.md\nDESIGN={d / 'in' / 'design' / 'design.yaml'}\nREPO={pack.repo}\n"
        f"CRITIC_OUT={d / 'out'}\n{pack.target}\n\nAVOID:\n{pack.run.avoid}\n\n"
        f"{(HERE / 'DESIGN_CRITIC_PROMPT.md').read_text()}"
    )
    pack.run_role("critic", f"design{n}", text, d / "out", d, (d / "in", pack.repo, pack.tools))
    return True


def has_selected_design(pack: Pack) -> bool:
    """Design rounds until enough side tasks survive the critic; their ids go to `design/selected.json`."""
    selected = pack.d / "design" / "selected.json"
    if selected.exists():
        return True
    for n in range(1, pack.run.limits.design_rounds + 1):
        if not has_design_critique(pack, n):
            return False
        try:
            critique = DesignCritique.read(pack.d / "design" / f"r{n}" / "out" / "design_critique.json")
        except (OSError, ValidationError):
            pack.log(f"design round {n} wrote no readable design_critique.json")
            return False
        chosen = select(critique, distinct=bool(pack.target))
        pack.log(
            f"design round {n}: kept {len(critique.kept)} of {len(critique.side_tasks)}, selected {chosen}",
        )
        if len(chosen) == SELECTED:
            selected.write_text(json.dumps(chosen))
            return True
        if n < pack.run.limits.design_rounds and not (pack.d / "generator" / f"redesign{n}.exit").exists():
            pack.send_to_generator(
                f"redesign{n}",
                prompt("REDESIGN_PROMPT.md", critique=critique.findings_text()),
            )
    return False


def build(pack: Pack) -> None:
    """The generator builds the selected side tasks and the main tasks into a pack."""
    if (pack.d / "generator" / "gen.exit").exists():
        return
    chosen = ", ".join(json.loads((pack.d / "design" / "selected.json").read_text()))
    stage3 = pack.tools / "stage3" / "stage3.py"
    pack.send_to_generator(
        "gen",
        prompt("BUILD_PROMPT.md", selected=chosen, out=pack.out, repo=pack.repo, stage3=stage3),
    )
