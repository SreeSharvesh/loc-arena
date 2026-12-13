"""Check docstrings in changed Python files against the PR base: a line cap, or no growth."""

from __future__ import annotations

import argparse
import ast
import inspect
import subprocess
import tomllib
from pathlib import Path
from typing import NamedTuple

from check_file_size import changed_files

DEFINITIONS = (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)


class Docstring(NamedTuple):
    """Where a docstring starts, how many lines it spans, and its text."""

    line: int
    lines: int
    text: str


def read_docstrings(source: str) -> dict[str, Docstring]:
    """Each docstring in ``source`` by the dotted name of what it documents, ``""`` for the module."""
    found: dict[str, Docstring] = {}

    def visit(node: ast.AST, name: str) -> None:
        if isinstance(node, (ast.Module, *DEFINITIONS)) and (text := ast.get_docstring(node, clean=False)):
            found[name] = Docstring(node.body[0].lineno, text.count("\n") + 1, text)
        for child in ast.iter_child_nodes(node):
            visit(child, f"{name}.{child.name}".lstrip(".") if isinstance(child, DEFINITIONS) else name)

    visit(ast.parse(source), "")
    return found


def read_base(ancestor: str, path: str) -> dict[str, Docstring]:
    """The docstrings of ``path`` as it was at ``ancestor``."""
    return read_docstrings(subprocess.check_output(["git", "show", f"{ancestor}:{path}"], text=True))


def main() -> int:
    """Fail on a docstring over the cap that is new to its file, or longer than it was there."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="origin/main", help="PR target ref or SHA; defaults to origin/main")
    base = parser.parse_args().base
    settings = tomllib.loads(Path("pyproject.toml").read_text())["tool"]["check-docstrings"]
    cap, included = settings["max-lines"], tuple(settings["paths"])
    ancestor = subprocess.check_output(["git", "merge-base", base, "HEAD"], text=True).strip()
    touched = subprocess.check_output(
        ["git", "diff", "--name-only", "--no-renames", "--diff-filter=DM", "-z", ancestor, "--"],
        text=True,
    )
    moved = {
        inspect.cleandoc(docstring.text)
        for path in touched.split("\0")
        if path.endswith(".py") and path.startswith(included)
        for docstring in read_base(ancestor, path).values()
    }
    failures = 0
    for name, original in changed_files(ancestor):
        if not name.endswith(".py") or not name.startswith(included):
            continue
        before = read_base(ancestor, original) if original else {}
        for what, docstring in read_docstrings(Path(name).read_text()).items():
            limit = max(cap, before[what].lines if what in before else 0)
            if docstring.lines > limit and inspect.cleandoc(docstring.text) not in moved:
                print(f"{name}:{docstring.line}: {what or 'module'} docstring is {docstring.lines} lines.")
                failures += 1
    if failures:
        print(f"Keep a docstring to {cap} lines (summary, blank, one line of why) or its length in the base.")
        return 1
    print(f"Changed docstrings are at most {cap} lines, or no longer than in the base.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
