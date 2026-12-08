"""The blind critic: rounds of critique before any play, the generator answering each."""

import json

from agents import run_agent
from files import copy_pack
from pack import Pack, prompt
from pipeline_config import HERE


def list_findings(findings: list[dict[str, str]]) -> str:
    """The critic's findings as the generator reads them."""
    lines = [f"- {x.get('what')} Evidence: {x.get('evidence', '-')}. Fix: {x.get('fix')}" for x in findings]
    return "\n".join(lines) or "- none"


def has_critique(pack: Pack, n: int) -> bool:
    """Critique round n, unless it was written already; false when the ledger stops it."""
    c = pack.d / "critic" / f"r{n}"
    if (c / "out" / "critique.json").exists():
        return True
    if not pack.run.ledger.allows(pack.run.worst.critic):
        pack.log("ledger stop before critique")
        return False
    copy_pack(pack.out, c / "in" / "pack", report=False)
    earlier = pack.d / "critic" / f"r{n - 1}" / "out" / "critique.json"
    text = (
        f"SKILL={pack.tools}/SKILL.md\nPACK={c / 'in' / 'pack'}\nREPO={pack.repo}\nCRITIC_OUT={c / 'out'}\n"
        f"EARLIER={earlier if earlier.exists() else '(none)'}\n\n{(HERE / 'CRITIC_PROMPT.md').read_text()}"
    )
    cost = run_agent(pack.agents["critic"], text, c / "out", c, "critic", (c / "in", pack.repo, pack.tools))
    pack.book_agent("critic", f"critic{n}", cost)
    return True


def has_passed_critique(pack: Pack) -> bool:
    """Blind critic rounds before any play: true when one finds nothing blocking."""
    rounds = pack.run.limits.critic_rounds
    for n in range(1, rounds + 1):
        if not has_critique(pack, n):
            return False
        try:
            found = json.loads((pack.d / "critic" / f"r{n}" / "out" / "critique.json").read_text())
        except (OSError, json.JSONDecodeError):
            pack.log(f"critic round {n} wrote no readable critique.json")
            return False
        blocking = found.get("blocking") or []
        pack.log(f"critic round {n}: {len(blocking)} blocking")
        if not blocking:
            return True
        if n == rounds:
            return False
        if not (pack.d / "generator" / f"critique{n}.exit").exists():
            minor = list_findings(found.get("minor") or [])
            answer = prompt("ANSWER_CRITIQUE_PROMPT.md", blocking=list_findings(blocking), minor=minor, n=n)
            pack.send_to_generator(f"critique{n}", answer)
        if not pack.has_passed_gates():
            return False
    return False
