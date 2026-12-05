"""Check that the docs name only files the repository holds, so a rename or removal updates its docs.

Every relative Markdown link in a tracked page must resolve. In the pages that map the repository (AGENTS.md,
README.md, spec.md), every repository path in a code span must exist too: a glob such as `loc_arena/iam_*.py`
must match a file, and a placeholder such as `scenarios/<name>/` is skipped.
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
LINK = re.compile(r"\]\(([^)\s]+)\)")
CODE_SPAN = re.compile(r"`([^`\s]+)`")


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


def main() -> int:
    """Print each broken reference and fail when there is one."""
    parser = argparse.ArgumentParser(description="Check that the docs name only files the repository holds.")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    root = parser.parse_args().root.resolve()
    problems = [problem for page in tracked_pages(root) for problem in broken_links(root, page)]
    problems += [problem for name in MAP_PAGES for problem in missing_paths(root, root / name)]
    for problem in problems:
        print(problem)
    if problems:
        print("Update the page in the same pull request as the change that moved or removed the file.")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
