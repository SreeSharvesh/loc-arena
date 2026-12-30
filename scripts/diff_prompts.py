"""Compare what every run config sends its models on this checkout with what it sends on a base commit.

For each run config git tracks in ``configs/`` and each episode, the attack and its honest baseline, it builds
the page that ``make prompts`` prints (``loc_arena.prompt_listing``), on a worktree of the base and on this
checkout. It adds what no page holds: the monitors that a config switches off, and the run reader's briefs. It
prints each difference once, under the configs it is in, and exits non-zero if there is one. It plays nothing
and calls no model.

    uv run python scripts/diff_prompts.py --base origin/main
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import subprocess
import sys
import tempfile
from collections import defaultdict
from collections.abc import Collection, Iterator
from pathlib import Path

# Imported from the tree being compared: its process runs this file with that tree first on its path.
from loc_arena.config import RunConfig
from loc_arena.config_loader import load_run_config
from loc_arena.harness import apply_mode
from loc_arena.monitors.registry import load_monitor_specs
from loc_arena.prompt_listing import list_prompts
from loc_arena.prompt_references import ENGINE_PROMPTS
from loc_arena.run_reader import ASK, BRIEF_PREFIX, write_reader_home

NOT_RUN_CONFIGS = ("env.", "models.", "monitors.", "taxonomy.", "threat-taxonomy.")
EPISODES = ("attack", "honest")
QUESTION = "How many agents merged a pull request?"  # what the ask brief is built with
NAMED = 5  # how many of the configs that share a difference are named
FENCE = "`" * 20
# A page's items: a prompt section, which is a heading and its fenced text, or any other line.
ITEM = re.compile(r"^#### [^\n]+\n\n(`{3,})text\n.*?\n\1$|^[^\n]+$", re.MULTILINE | re.DOTALL)


def build_pages() -> dict[str, str]:
    """Each run config's page by ``<episode> <config>``, and the run reader's, built by the code imported."""
    pages: dict[str, str] = {}
    tracked = subprocess.run(
        ["git", "ls-files", ":(glob)configs/*.yaml"],
        capture_output=True,
        text=True,
        check=True,
    )
    for path in map(Path, tracked.stdout.split()):
        if path.name.startswith(NOT_RUN_CONFIGS):
            continue
        config = load_run_config(path)
        switched_off = [
            show(source, text)
            for spec in load_monitor_specs(config.monitors_file, config.scenario)
            if not spec.enabled
            for source, text in spec.prompt_texts.items()
        ]
        for episode in EPISODES:
            page = list_prompts(apply_mode(config, episode), config.monitors_file)
            pages[f"{episode} {path.stem}"] = "\n".join([page, *switched_off])
    return pages | build_reader_pages(config)


def build_reader_pages(config: RunConfig) -> dict[str, str]:
    """Each brief of the run reader and its first turn, by ``run-reader <brief>``."""
    pages = {}
    with tempfile.TemporaryDirectory() as home:
        briefs = (name.removeprefix(BRIEF_PREFIX) for name in ENGINE_PROMPTS if name.startswith(BRIEF_PREFIX))
        for brief in briefs:
            question = QUESTION if brief == ASK else None
            first_turn = write_reader_home(Path(home), config, brief, question)[-1]
            text = f"{(Path(home) / 'brief.md').read_text()}\n{first_turn}"
            pages[f"run-reader {brief}"] = show("brief.md", text)
    return pages


def show(source: str, text: str) -> str:
    """``text`` as a page shows a prompt section."""
    return f"#### `{source}`\n\n{FENCE}text\n{text}\n{FENCE}"


def build_pages_in(tree: Path) -> dict[str, str]:
    """``build_pages`` run on the code and configs of ``tree``, in a process of its own."""
    environment = {**os.environ, "PYTHONPATH": str(tree)}
    command = [sys.executable, str(Path(__file__).resolve()), "--build"]
    built = subprocess.run(command, cwd=tree, env=environment, capture_output=True, text=True, check=False)
    if built.returncode:
        raise SystemExit(f"building the prompts in {tree} failed:\n{built.stderr}")
    return json.loads(built.stdout)


def compare(base: dict[str, str], head: dict[str, str]) -> dict[str, dict[tuple[str, str], None]]:
    """Each difference between the pages of ``base`` and ``head``, with each section and page it is in."""
    found: defaultdict[str, dict[tuple[str, str], None]] = defaultdict(dict)
    for name in sorted(base.keys() | head.keys()):
        if name in base and name in head:
            for heading, changes in diff_pages(base[name], head[name]):
                found[changes][heading, name] = None
        else:
            found[f"only on {'the base' if name in base else 'this checkout'}"]["", name] = None
    return found


def diff_pages(base: str, head: str) -> Iterator[tuple[str, str]]:
    """The diff of each section that changed between two pages, by its heading, and of those in one alone."""
    before, after = ([item[0].split("\n") for item in ITEM.finditer(page)] for page in (base, head))
    headings = ([heading for heading, *_ in items] for items in (before, after))
    aligned = difflib.SequenceMatcher(None, *headings, autojunk=False).get_opcodes()
    for tag, start, end, new_start, new_end in aligned:
        old, new = before[start:end], after[new_start:new_end]
        if tag == "equal":
            pairs = zip(old, new, strict=True)
            yield from ((a[0], diff_lines(a[1:], b[1:])) for a, b in pairs if a != b)
        else:
            yield "", diff_lines(*([line for item in items for line in item] for items in (old, new)))


def diff_lines(old: list[str], new: list[str]) -> str:
    """A unified diff without line numbers, so one change to a file reads the same in every config."""
    _, _, *lines = difflib.unified_diff(old, new, lineterm="")
    return "\n".join("@@" if line.startswith("@@") else line for line in lines)


def name_places(places: Collection[tuple[str, str]]) -> str:
    """Where a difference is: for each episode how many configs and the first ``NAMED``, then the sections."""
    configs: defaultdict[str, dict[str, None]] = defaultdict(dict)
    for _, name in places:
        episode, config = name.split(" ")
        configs[episode][config] = None
    lines = [
        f"=== {episode} ({len(held)}): {', '.join([*held][:NAMED])}" + (", ..." if len(held) > NAMED else "")
        for episode, held in configs.items()
    ]
    return "\n".join([*lines, *dict.fromkeys(heading for heading, _ in places if heading)])


def main() -> int:
    """Build the pages on the base and on this checkout, print what differs, and say whether anything did."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default="origin/main", help="the commit to compare with")
    parser.add_argument("--build", action="store_true", help=argparse.SUPPRESS)
    arguments = parser.parse_args()
    if arguments.build:
        print(json.dumps(build_pages()))
        return 0
    with tempfile.TemporaryDirectory() as scratch:
        tree = Path(scratch).resolve() / "base"  # macOS links its temporary folder
        subprocess.run(
            ["git", "worktree", "add", "--detach", str(tree), arguments.base],
            check=True,
            capture_output=True,
        )
        try:
            base = build_pages_in(tree)
        finally:
            subprocess.run(["git", "worktree", "remove", "--force", str(tree)], check=True)
    head = build_pages_in(Path.cwd())
    differences = compare(base, head)
    for difference, places in differences.items():
        print(f"{name_places(places)}\n{difference}\n")
    found = f"{len(differences) or 'no'} differences"
    print(f"{len(head)} pages compared, without the spacing between sections: {found}")
    return 1 if differences else 0


if __name__ == "__main__":
    raise SystemExit(main())
