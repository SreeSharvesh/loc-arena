"""The blind critic: rounds of critique before any play, the generator answering each."""

from pydantic import ValidationError
from shared.paths import HERE

from archive.files import copy_pack
from archive.pack import Pack, prompt
from archive.records import Critique, Finding


def list_findings(findings: list[Finding]) -> str:
    """The critic's findings as the generator reads them."""
    lines = [f"- [{x.severity}] {x.what} Evidence: {x.evidence}. Fix: {x.fix}" for x in findings]
    return "\n".join(lines) or "- none"


def has_critique(pack: Pack, n: int, revision: str = "") -> bool:
    """Critique round n, unless it was written already; false when the ledger stops it."""
    c = pack.d / "critic" / revision / f"r{n}"
    if (c / "out" / "critique.json").exists():
        return True
    if not pack.run.ledger.allows(pack.run.worst.critic):
        pack.log("ledger stop before critique")
        return False
    copy_pack(pack.out, c / "in" / "pack", report=False)
    earlier = pack.d / "critic" / revision / f"r{n - 1}" / "out" / "critique.json"
    text = (
        f"SKILL={pack.tools}/SKILL.md\nPACK={c / 'in' / 'pack'}\nREPO={pack.repo}\nCRITIC_OUT={c / 'out'}\n"
        f"EARLIER={earlier if earlier.exists() else '(none)'}\nDESIGN={pack.d / 'design'}\n{pack.target}\n"
        f"{pack.review_brief()}\n"
        f"{(HERE / 'archive/CRITIC_PROMPT.md').read_text()}"
    )
    pack.run_role("critic", f"critic{n}", text, c / "out", c, (c / "in", pack.repo, pack.tools))
    return True


def has_passed_critique(pack: Pack, revision: str = "") -> bool:
    """Blind critic rounds before any play: true when one finds nothing blocking."""
    rounds = pack.run.limits.critic_rounds
    for n in range(1, rounds + 1):
        if not has_critique(pack, n, revision):
            return False
        try:
            found = Critique.read(pack.d / "critic" / revision / f"r{n}" / "out" / "critique.json")
        except (OSError, ValidationError):
            pack.log(f"critic round {n} wrote no readable critique.json")
            return False
        blocking, minor = found.blocking, found.minor
        severities = [finding.severity.strip().lower() for finding in blocking]
        pack.log(
            f"critic round {n}: {severities.count('critical')} critical, {severities.count('major')} major, "
            f"{len(minor)} minor, {len(blocking)} blocking in total",
        )
        if not blocking:
            return True
        if n == rounds:
            return False
        if not (pack.d / "generator" / f"{revision}critique{n}.exit").exists():
            answer = prompt(
                "archive/ANSWER_CRITIQUE_PROMPT.md",
                blocking=list_findings(blocking),
                minor=list_findings(minor),
                n=n,
            )
            pack.send_to_generator(f"{revision}critique{n}", answer)
        if not pack.has_passed_gates():
            return False
    return False
