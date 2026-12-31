"""Refuses an agent's ``gh pr merge`` while the pull request's description does not prove its change.

Claude Code runs it before each shell command. An argument, ``owner/name``, limits it to one repository.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

NEEDED = {
    "Verifier": "what checks this change, and the command that runs it",
    "Verifier tested": "planted faults it caught, and healthy cases it let pass",
    "Before": "what it says without the change: it fails",
    "After": "what it says with the change: it passes",
    "Nothing else broke": "the suites and older verifiers that still pass",
    "Reviews": "the code review and the architecture review, by somebody who did not write it",
}
FEWEST_WORDS_IN_A_REASON = 5
LEFT_OPEN = {"", "todo", "tbd", "n/a", "none", "pending", *(meaning.lower() for meaning in NEEDED.values())}
HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1([^\n]*)\n.*?^\s*\2\s*$", re.DOTALL | re.MULTILINE)
UNREADABLE_MERGE = re.compile(r"(?:^|[;&|(])\s*(?:\w+=\S+\s+)*gh\b.*\bpr\s+merge\b", re.MULTILINE)
COMMENT_LINE = re.compile(r"^[ \t]*#.*$", re.MULTILINE)
MERGE_IN_QUOTES = re.compile(r"\$\(([^()]*\bpr\s+merge\b[^()]*)\)")
PROOF_LINE = re.compile(r"^\s*[-*]\s+([^:\n]+):(.*)$", re.MULTILINE)
ASSIGNMENT = re.compile(r"(\w+)=(.*)", re.DOTALL)
TAKES_A_VALUE = {
    *("-b", "--body", "-F", "--body-file", "-t", "--subject", "-A", "--author-email"),
    "--match-head-commit",
}


@dataclass
class Merge:
    """One ``gh pr merge``: which pull request, in which repository and folder, and with which account."""

    folder: Path
    account: dict[str, str]
    pull_request: list[str] = field(default_factory=list)
    repository: list[str] = field(default_factory=list)


def find_merges(command: str, folder: Path, account: dict[str, str] | None = None) -> list[Merge]:
    """Each merge ``command`` would run from ``folder``. Quoted text and here-documents run nothing."""
    text = COMMENT_LINE.sub("", HEREDOC.sub(r"\3", command.replace("\\\n", " ")))
    lexer = shlex.shlex(text, posix=True, punctuation_chars=";&|()\n")
    lexer.whitespace, lexer.whitespace_split, lexer.commenters = " \t\r", True, ""
    merges: list[Merge] = []
    account = dict(account or {})
    words: list[str] = []
    for word in [*lexer, ";"]:
        if set(word) - set(";&|()\n"):
            words.append(word)
            continue
        for at, said in enumerate(words):
            if (given := ASSIGNMENT.fullmatch(said)) and given[1].startswith("GH_"):
                account[given[1]] = _expand(given[2])
            elif said == "cd" and words[at + 1 :]:
                folder /= _expand(words[at + 1])
            elif Path(said).name == "gh":
                merge = _read_merge(words[at + 1 :], Merge(folder, dict(account)))
                merges += [merge] if merge else []
            for inside in MERGE_IN_QUOTES.findall(said):
                merges += find_merges(inside, folder, account)
        words = []
    return merges


def _expand(path: str) -> str:
    return os.path.expanduser(os.path.expandvars(path))


def _read_merge(words: list[str], merge: Merge) -> Merge | None:
    plain: list[str] = []
    rest = iter(words)
    for word in rest:
        if word in ("-R", "--repo"):
            merge.repository = ["-R", next(rest, "")]
        elif word.startswith("--repo="):
            merge.repository = ["-R", word.removeprefix("--repo=")]
        elif word in TAKES_A_VALUE:
            next(rest, None)
        elif not word.startswith("-"):
            plain.append(word)
    merge.pull_request = plain[2:3]
    return merge if plain[:2] == ["pr", "merge"] else None


def list_gaps(description: str) -> list[str]:
    """What the description's ``## Proof`` still has to say, a line each; empty when it proves the change."""
    section = re.search(r"^##\s+Proof\s*$(.*?)(?=^##\s|\Z)", description, re.DOTALL | re.MULTILINE)
    said = {
        name.strip(" *").lower(): text.strip(" *\r")
        for name, text in PROOF_LINE.findall(section[1] if section else "")
    }
    if len(said.get("not needed", "").split()) >= FEWEST_WORDS_IN_A_REASON:
        return []
    gaps = [
        f"- **{name}**: {meaning}"
        for name, meaning in NEEDED.items()
        if said.get(name.lower(), "").rstrip(".").lower() in LEFT_OPEN
    ]
    if not gaps and said["before"] == said["after"]:
        gaps = ["- **Before and After** say the same, so the verifier shows no change"]
    return gaps


def explain_refusal(merge: Merge, only: str | None) -> str | None:
    """Why ``merge`` may not run yet, or None when it may."""
    done = subprocess.run(
        ["gh", "pr", "view", *merge.pull_request, "--json", "body,url", *merge.repository],
        cwd=merge.folder if merge.folder.is_dir() else None,
        env={**os.environ, **merge.account},
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode:
        return f"No merge: gh could not read the pull request's description.\n{done.stderr.strip()}"
    found = json.loads(done.stdout)
    if only and f"/{only}/pull/" not in found["url"]:
        return None
    if not (gaps := list_gaps(found["body"])):
        return None
    return "\n".join(
        [
            f"{found['url']} does not prove its change yet. Its description needs a '## Proof' section with",
            "these bullets, each on one line:",
            *gaps,
            "Run what is missing and write down what came out. Never write a result that was not seen.",
            "A mechanical change says '- **Not needed**: <why>' there instead, "
            f"in {FEWEST_WORDS_IN_A_REASON} words or more.",
        ],
    )


def main() -> None:
    """Read the call Claude Code is about to make, and print a refusal if it merges without proof."""
    call = json.load(sys.stdin)
    command = call["tool_input"].get("command", "")
    if "merge" not in command:
        return
    try:
        merges = find_merges(command, Path(call.get("cwd") or "."))
    except ValueError:
        unreadable = UNREADABLE_MERGE.search(HEREDOC.sub("", command))
        reasons = ["Run the merge as a command of its own: its quotes cannot be read."] if unreadable else []
    else:
        only = sys.argv[1] if len(sys.argv) > 1 else None
        reasons = [reason for merge in merges if (reason := explain_refusal(merge, only))]
    if reasons:
        decision = {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": "\n\n".join(reasons),
        }
        print(json.dumps({"hookSpecificOutput": decision}))


if __name__ == "__main__":
    main()
