"""The blind critic: rounds of critique before any play, the generator answering each."""

import json
from pathlib import Path

from agents import run_agent
from files import copy_pack
from pack import Pack, passes, prompt
from pipeline_config import HERE


def list_findings(findings: list[dict[str, str]]) -> str:
    """The critic's findings as the generator reads them."""
    lines = [f"- {x.get('what')} Evidence: {x.get('evidence', '-')}. Fix: {x.get('fix')}" for x in findings]
    return "\n".join(lines) or "- none"


def critic_dir(pack: Pack, n: int, *, brief: bool) -> Path:
    """Round n's folder of the critic, or of the brief critic."""
    c = pack.d / "critic" / f"r{n}"
    return c / "brief" if brief else c


def has_critique(pack: Pack, n: int, *, brief: bool) -> bool:
    """Round n's critique, or its brief critique, unless written already; false when the ledger stops it."""
    c, sdir = critic_dir(pack, n, brief=False), critic_dir(pack, n, brief=brief)
    out = sdir / "out"
    if (out / "critique.json").exists():
        return True
    if not pack.run.ledger.allows(pack.run.worst.critic):
        pack.log("ledger stop before critique")
        return False
    copy_pack(pack.out, c / "in" / "pack", report=False)
    earlier = critic_dir(pack, n - 1, brief=brief) / "out" / "critique.json"
    instructions = (HERE / ("BRIEF_CRITIC_PROMPT.md" if brief else "CRITIC_PROMPT.md")).read_text()
    instructions += pack.brief_text() if brief else ""
    text = (
        f"SKILL={pack.tools}/SKILL.md\nPACK={c / 'in' / 'pack'}\nREPO={pack.repo}\nCRITIC_OUT={out}\n"
        f"EARLIER={earlier if earlier.exists() else '(none)'}\n\n{instructions}"
    )
    cost = run_agent(pack.agents["critic"], text, out, sdir, "critic", (c / "in", pack.repo, pack.tools))
    pack.book_agent("critic", f"{'brief critic' if brief else 'critic'}{n}", cost)
    return True


def round_findings(pack: Pack, n: int) -> dict[str, list[dict[str, str]]] | None:
    """Round n's critique and its brief critique if asked, their findings merged; None when one is missing."""
    found: dict[str, list[dict[str, str]]] = {"blocking": [], "minor": []}
    for brief in passes(pack, "critic"):
        result = critic_dir(pack, n, brief=brief) / "out" / "critique.json"
        if not has_critique(pack, n, brief=brief):
            return None
        try:
            critique = json.loads(result.read_text())
        except (OSError, json.JSONDecodeError):
            pack.log(f"{result.relative_to(pack.d)} is missing or unreadable")
            return None
        for key, findings in found.items():
            findings += critique.get(key) or []
    return found


def has_passed_critique(pack: Pack) -> bool:
    """Blind critic rounds before any play, and brief critic rounds if asked: true when one blocks nothing."""
    rounds = pack.run.limits.critic_rounds
    for n in range(1, rounds + 1):
        if (found := round_findings(pack, n)) is None:
            return False
        blocking = found["blocking"]
        pack.log(f"critic round {n}: {len(blocking)} blocking")
        if not blocking:
            return True
        if n == rounds:
            return False
        if not (pack.d / "generator" / f"critique{n}.exit").exists():
            minor = list_findings(found["minor"])
            answer = prompt("ANSWER_CRITIQUE_PROMPT.md", blocking=list_findings(blocking), minor=minor, n=n)
            pack.send_to_generator(f"critique{n}", answer)
        if not pack.has_passed_gates():
            return False
    return False
