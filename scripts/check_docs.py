"""Check that the docs describe the repository as it is: real files, and the current state rather than a plan.

Every relative link and image in a tracked page must resolve, to its anchor too when it names one. In the
pages that map the repository (AGENTS.md, README.md, spec.md), every repository path in a code span must
exist: a glob such as `loc_arena/iam_*.py` must match a file, and a placeholder such as `scenarios/<name>/`
is skipped. And no page reads as a plan: no checklist, no `Status:` line, no Plan, Done when or Where this
goes section, no numbered step in a heading and no built or planned column. What is still to do goes under a
page's `## Not built`, as plain statements. Fenced code is not read.
"""

from __future__ import annotations

import argparse
import re
import subprocess
from collections.abc import Iterator
from functools import cache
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
FENCE = re.compile(r"^\s*(```|~~~)")
LINK = re.compile(r"\]\(<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\)")
IMAGE = re.compile(r"<img\b[^>]*\bsrc=\"([^\"]+)\"")
CODE_SPAN = re.compile(r"`([^`\s]+)`")
EXPLICIT_ANCHOR = re.compile(r"<a\s[^>]*\b(?:id|name)=\"([^\"]+)\"")
HEADING = re.compile(r"^#{1,6}\s+(.*?)\s*#*\s*$")
PLAN_SECTION = re.compile(r"^#+ (Plan|Done when|Where this goes|Roadmap|Next steps)\b", re.IGNORECASE)
PLAN_LINES = (
    (re.compile(r"^\s*[-*+] \[[ xX]\] "), "a checklist item"),
    (re.compile(r"^\W*Status\W*:"), "a status line"),
    (PLAN_SECTION, "a plan section"),
    (re.compile(r"^#+ .*\((step|slice|phase) \d+\)", re.IGNORECASE), "a numbered step in a heading"),
    (re.compile(r"\|\s*(built|planned|in progress|not started)\s*\|$", re.IGNORECASE), "a status column"),
)


def tracked_pages(root: Path) -> list[Path]:
    """The Markdown pages git tracks, except company code, scenario prompts and personal folders."""
    listing = subprocess.check_output(["git", "ls-files", "-z", "*.md"], cwd=root, text=True)  # noqa: S607
    return [root / name for name in listing.split("\0") if name and not name.startswith(SKIPPED_PREFIXES)]


def prose_lines(page: Path) -> Iterator[tuple[int, str]]:
    """Each numbered line of ``page`` outside fenced code."""
    in_code = False
    for number, line in enumerate(page.read_text(encoding="utf-8").splitlines(), 1):
        if FENCE.match(line):
            in_code = not in_code
        elif not in_code:
            yield number, line


@cache
def anchors(page: Path) -> frozenset[str]:
    """The anchors of ``page``: GitHub's for each heading, and each explicit `<a id>`.

    GitHub lowercases a heading, drops its punctuation, joins its words with hyphens and numbers a repeat.
    """
    found: set[str] = set()
    repeats: dict[str, int] = {}
    for _, line in prose_lines(page):
        found.update(EXPLICIT_ANCHOR.findall(line))
        if heading := HEADING.match(line):
            text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading.group(1)).lower()
            slug = re.sub(r"[^\w\- ]", "", text).replace(" ", "-")
            seen = repeats.get(slug, 0)
            found.add(slug if seen == 0 else f"{slug}-{seen}")
            repeats[slug] = seen + 1
    return frozenset(found)


def broken_links(root: Path, page: Path) -> Iterator[str]:
    """Each relative link or image in ``page`` whose file, or the anchor in it, is missing."""
    for number, line in prose_lines(page):
        for target in [*LINK.findall(line), *IMAGE.findall(line)]:
            if "://" in target or target.startswith(("mailto:", "data:")):
                continue
            file_part, _, anchor = target.partition("#")
            destination = (page.parent / file_part).resolve() if file_part else page
            where = f"{page.relative_to(root)}:{number}"
            if not destination.exists():
                yield f"{where}: link to {target}, which does not exist"
            elif anchor and destination.suffix == ".md" and anchor.lower() not in anchors(destination):
                yield f"{where}: link to {target}, whose page has no heading #{anchor}"


def missing_paths(root: Path, page: Path) -> Iterator[str]:
    """Each repository path a map page names in a code span that matches nothing in the checkout."""
    for number, line in prose_lines(page):
        for match in CODE_SPAN.finditer(line):
            path = match.group(1).rstrip(".,;:")
            if not path.startswith(REPOSITORY_ROOTS) or "<" in path or "$" in path:
                continue
            if not any(root.glob(path.rstrip("/"))):
                yield f"{page.relative_to(root)}:{number}: {path} does not exist"


def plan_lines(root: Path, page: Path) -> Iterator[str]:
    """Each line of ``page`` written as a plan."""
    for number, line in prose_lines(page):
        for pattern, kind in PLAN_LINES:
            if pattern.search(line.rstrip()):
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
