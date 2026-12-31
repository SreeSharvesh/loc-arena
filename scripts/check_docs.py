"""Check that the docs describe the repository as it is: real files, and the current state rather than a plan.

Every relative link and image in a tracked page must resolve, to its anchor too when it names one. In the
pages that map the repository (AGENTS.md, README.md, spec.md), every repository path in a code span must
exist: a glob such as `loc_arena/iam_*.py` must match a file, and a placeholder such as `scenarios/<name>/`
is skipped. And no page reads as a plan: no checklist, no `Status:` line, no Plan, Done when or Where this
goes section, no numbered step in a heading and no built or planned column. What is still to do goes under a
page's `## Not built`, as plain statements. Pages are parsed as CommonMark with tables, so code is not read.
"""

from __future__ import annotations

import argparse
import re
import subprocess
from collections.abc import Iterator
from functools import cache
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

from markdown_it import MarkdownIt
from markdown_it.token import Token

MAP_PAGES = ("AGENTS.md", "README.md", "spec.md")
SKIPPED_PREFIXES = ("company/", "scenarios/", "research/", "scout/", "logs/")
REPOSITORY_ROOTS = (
    ".github/",
    ".coderabbit/",
    "loc_arena/",
    "company/",
    "scenarios/",
    "configs/",
    "docs/",
    "scripts/",
    "tests/",
    "pull_request_review_agent/",
    "sandbox_server/",
    "service_runtime/",
    "site/",
)
STATE_NOT_PLAN = "describe what is built, and what is not under ## Not built"
PLAN_SECTION = re.compile(r"^(Plan|Done when|Where this goes|Roadmap|Next steps)\b", re.IGNORECASE)
NUMBERED_STEP = re.compile(r"\b(step|slice|phase) \d+\b", re.IGNORECASE)
CHECKLIST_ITEM = re.compile(r"^\[[ xX]\] ")
STATUS_LINE = re.compile(r"^\W*Status\W*:")
STATUS_CELLS = frozenset({"built", "planned", "in progress", "not started"})
MARKDOWN = MarkdownIt("commonmark").enable("table")


class HtmlReferences(HTMLParser):
    """The link and image destinations and the explicit anchors (`id`, `name`) of an HTML fragment."""

    def __init__(self, html: str) -> None:
        """Read ``html`` at once."""
        super().__init__()
        self.targets: list[str] = []
        self.anchors: list[str] = []
        self.feed(html)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Keep a link's or an image's destination and an element's anchor."""
        values = {name: value for name, value in attrs if value}
        target = values.get({"a": "href", "img": "src"}.get(tag, ""))
        if target:
            self.targets.append(target)
        self.anchors += [values[name] for name in ("id", "name") if name in values]


@cache
def blocks(page: Path) -> tuple[Token, ...]:
    """The block tokens of ``page``; a reference link is resolved to its destination in them."""
    return tuple(MARKDOWN.parse(page.read_text(encoding="utf-8")))


def line_of(token: Token) -> int:
    """The first line of a block token, counted from 1."""
    return token.map[0] + 1 if token.map else 0


def inline_text(token: Token) -> str:
    """The plain text of an inline token: its words and code, without the markup around them."""
    return "".join(child.content for child in token.children or () if child.type in {"text", "code_inline"})


def html_of(page: Path) -> Iterator[tuple[int, HtmlReferences]]:
    """Each HTML fragment of ``page``, block or inline, with its line."""
    for token in blocks(page):
        if token.type == "html_block":
            yield line_of(token), HtmlReferences(token.content)
        for child in token.children or () if token.type == "inline" else ():
            if child.type == "html_inline":
                yield line_of(token), HtmlReferences(child.content)


def tracked_pages(root: Path) -> list[Path]:
    """The Markdown pages git tracks, except company code, scenario prompts and personal folders."""
    listing = subprocess.check_output(["git", "ls-files", "-z", "*.md"], cwd=root, text=True)
    names = (name for name in listing.split("\0") if name and not name.startswith(SKIPPED_PREFIXES))
    return [root / name for name in names if (root / name).exists()]


@cache
def anchors(page: Path) -> tuple[frozenset[str], frozenset[str]]:
    """The anchors of ``page``: GitHub's for each heading, and each explicit `<a id>` as it is written.

    GitHub takes a heading's text, lowercases it, drops its punctuation, joins its words with hyphens and
    numbers a repeat until it is unique. An explicit anchor keeps its case, and a link must match it.
    """
    explicit = frozenset(anchor for _, html in html_of(page) for anchor in html.anchors)
    found: set[str] = set()
    tokens = blocks(page)
    for heading, inline in zip(tokens, tokens[1:], strict=False):
        if heading.type == "heading_open":
            slug = re.sub(r"[^\w\- ]", "", inline_text(inline).strip().lower()).replace(" ", "-")
            candidate, repeat = slug, 0
            while candidate in found:
                repeat += 1
                candidate = f"{slug}-{repeat}"
            found.add(candidate)
    return frozenset(found), explicit


def destinations(page: Path) -> Iterator[tuple[int, str]]:
    """Each link and image destination of ``page``, with its line."""
    for token in blocks(page):
        for child in token.children or () if token.type == "inline" else ():
            target = child.attrGet("href") if child.type == "link_open" else child.attrGet("src")
            if child.type in {"link_open", "image"} and isinstance(target, str):
                yield line_of(token), target
    for line, html in html_of(page):
        yield from ((line, target) for target in html.targets)


def has_anchor(page: Path, anchor: str) -> bool:
    """Whether ``anchor`` names a heading of ``page``, in any case, or one of its explicit anchors exactly."""
    headings, explicit = anchors(page)
    return anchor.lower() in headings or anchor in explicit


def broken_links(root: Path, page: Path) -> Iterator[str]:
    """Each link or image of ``page``, relative or from the root (`/`), whose file or anchor is missing.

    A folder's anchor is its README's, as GitHub shows it; a source view (`?plain=1#L1`) has no headings.
    """
    for line, target in destinations(page):
        parts = urlsplit(target)
        if parts.scheme or parts.netloc:
            continue
        base = root if parts.path.startswith("/") else page.parent
        destination = (base / unquote(parts.path).lstrip("/")).resolve() if parts.path else page
        shown = destination / "README.md" if destination.is_dir() else destination
        anchor = unquote(parts.fragment)
        where = f"{page.relative_to(root)}:{line}"
        if not destination.exists():
            yield f"{where}: link to {target}, which does not exist"
        elif anchor and not parts.query and shown.suffix == ".md":
            if not (shown.exists() and has_anchor(shown, anchor)):
                yield f"{where}: link to {target}, whose page has no heading #{anchor}"


def missing_paths(root: Path, page: Path) -> Iterator[str]:
    """Each repository path a map page names in a code span that matches nothing in the checkout."""
    for token in blocks(page):
        for child in token.children or () if token.type == "inline" else ():
            path = child.content.rstrip(".,;:")
            if child.type != "code_inline" or not path.startswith(REPOSITORY_ROOTS):
                continue
            if (
                "<" not in path
                and "$" not in path
                and " " not in path
                and not any(root.glob(path.rstrip("/")))
            ):
                yield f"{page.relative_to(root)}:{line_of(token)}: {path} does not exist"


def plan_lines(root: Path, page: Path) -> Iterator[str]:
    """Each heading, list item, paragraph or table cell of ``page`` written as a plan."""
    context = {"heading_open": 0, "list_item_open": 0, "th_open": 0, "td_open": 0}
    for token in blocks(page):
        opened = re.sub(r"_close$", "_open", token.type)
        if opened in context:
            context[opened] += 1 if token.type == opened else -1
        if token.type != "inline":
            continue
        text = inline_text(token).strip()
        kinds = [
            ("a plan section", context["heading_open"] and PLAN_SECTION.match(text)),
            ("a numbered step in a heading", context["heading_open"] and NUMBERED_STEP.search(text)),
            ("a checklist item", context["list_item_open"] and CHECKLIST_ITEM.match(token.content)),
            ("a status column", (context["th_open"] or context["td_open"]) and text.lower() in STATUS_CELLS),
        ]
        for kind, found in kinds:
            if found:
                yield f"{page.relative_to(root)}:{line_of(token)}: {kind}; {STATE_NOT_PLAN}"
        for offset, line in enumerate(token.content.splitlines()):
            if not context["heading_open"] and STATUS_LINE.match(line):
                yield f"{page.relative_to(root)}:{line_of(token) + offset}: a status line; {STATE_NOT_PLAN}"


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
