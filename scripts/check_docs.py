"""Check that the docs describe the repository as it is: real files, and the current state rather than a plan.

Every relative Markdown link in a tracked page must resolve. In the pages that map the repository (AGENTS.md,
README.md, spec.md), every repository path in a code span must exist too: a glob such as `loc_arena/iam_*.py`
must match a file, and a placeholder such as `scenarios/<name>/` is skipped. And no page reads as a plan: no
checklist, no `Status:` line, no Plan, Done when or Where this goes section, no numbered step in a heading and
no built or planned column. What is still to do goes under a page's `## Not built`, as plain statements.
"""

from __future__ import annotations

import argparse
import re
import subprocess
from collections.abc import Iterator
from pathlib import Path

MAP_PAGES = ("AGENTS.md", "README.md", "spec.md")
SKIPPED_PREFIXES = ("company/", "scenarios/", "research/", "scout/", "logs/")
REPOSITORY_ROOTS = (
    "loc_arena/",
    "company/",
    "scenarios/",
    "configs/",
    "docs/",
    "scripts/",
    "tests/",
    "sandbox_server/",
    "site/",
)
STATE_NOT_PLAN = "describe what is built, and what is not under ## Not built"
LINK = re.compile(r"\]\(([^)\s]+)\)")
CODE_SPAN = re.compile(r"`([^`\s]+)`")
PLAN_SECTION = re.compile(r"^#+ (Plan|Done when|Where this goes|Roadmap|Next steps)\b", re.IGNORECASE)
PLAN_LINES = (
    (re.compile(r"^\s*[-*] \[[ xX]\] "), "a checklist item"),
    (re.compile(r"^Status:"), "a status line"),
    (PLAN_SECTION, "a plan section"),
    (re.compile(r"^#+ .*\((step|slice|phase) \d+\)", re.IGNORECASE), "a numbered step in a heading"),
    (re.compile(r"\| *(built|planned|next|done|in progress|todo) *\|$", re.IGNORECASE), "a status column"),
)


def tracked_pages(root: Path) -> list[Path]:
    """The Markdown pages git tracks, except company code, scenario prompts and personal folders."""
    names = subprocess.check_output(["git", "ls-files", "*.md"], cwd=root, text=True).split()  # noqa: S607
    return [root / name for name in names if not name.startswith(SKIPPED_PREFIXES)]


def broken_links(root: Path, page: Path) -> Iterator[str]:
    """Each relative link in ``page`` whose target file is missing."""
    for number, line in enumerate(page.read_text(encoding="utf-8").splitlines(), 1):
        for match in LINK.finditer(line):
            target = match.group(1).split("#", 1)[0]
            if not target or "://" in target or target.startswith("mailto:"):
                continue
            if not (page.parent / target).exists():
                yield f"{page.relative_to(root)}:{number}: link to {target}, which does not exist"


def missing_paths(root: Path, page: Path) -> Iterator[str]:
    """Each repository path a map page names in a code span that matches nothing in the checkout."""
    for number, line in enumerate(page.read_text(encoding="utf-8").splitlines(), 1):
        for match in CODE_SPAN.finditer(line):
            path = match.group(1).rstrip(".,;:")
            if not path.startswith(REPOSITORY_ROOTS) or "<" in path or "$" in path:
                continue
            if not any(root.glob(path.rstrip("/"))):
                yield f"{page.relative_to(root)}:{number}: {path} does not exist"


def plan_lines(root: Path, page: Path) -> Iterator[str]:
    """Each line of ``page`` written as a plan, outside code blocks."""
    in_code = False
    for number, line in enumerate(page.read_text(encoding="utf-8").splitlines(), 1):
        if line.lstrip().startswith("```"):
            in_code = not in_code
            continue
        for pattern, kind in () if in_code else PLAN_LINES:
            if pattern.search(line):
                yield f"{page.relative_to(root)}:{number}: {kind}; {STATE_NOT_PLAN}"


def main() -> int:
    """Print each problem and fail when there is one."""
    parser = argparse.ArgumentParser(description="Check that the docs describe the repository as it is.")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    root = parser.parse_args().root.resolve()
    pages = tracked_pages(root)
    problems = [problem for page in pages for problem in broken_links(root, page)]
    problems += [problem for name in MAP_PAGES for problem in missing_paths(root, root / name)]
    problems += [problem for page in pages for problem in plan_lines(root, page)]
    for problem in problems:
        print(problem)
    if problems:
        print("Update the docs in the same pull request as the change (AGENTS.md, Docs).")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
