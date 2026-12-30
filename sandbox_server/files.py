"""The file tools, run in an agent's sandbox on its checkout: read, write, edit, list and search.

Run where the agent's code runs, a path that code swaps for a link reaches nothing its ``bash`` could not.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from bisect import bisect_right
from collections.abc import Callable, Mapping, Sequence
from itertools import accumulate
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:  # run as a script, by ``run_in_child``, it starts at once: the standard library is enough
    from pydantic import JsonValue

    from sandbox_server.wire import FileTool

_HIDDEN = ("__pycache__", ".pytest_cache", ".git")

type Arguments = Mapping[str, JsonValue]
type Result = dict[str, JsonValue]


class Reach(NamedTuple):
    """What a file tool acts on: the agent's checkout, and the skills it may read, mounted in the sandbox."""

    checkout: Path
    skills: Path | None
    limit_bytes: int | None  # of a file's text or of matches in one result; none: all of it


def run_file_tool(
    checkout: Path,
    tool: FileTool,
    arguments: Arguments,
    skills: Path | None = None,
    limit_bytes: int | None = None,
) -> Result:
    """Run the file tool ``tool`` with ``arguments`` on ``checkout``; a malformed call is an error result.

    ``skills``, where the skills are mounted, is read too. A read cut at ``limit_bytes`` says how to go on.
    """
    try:
        return _TOOLS[tool](Reach(checkout, skills, limit_bytes), arguments)
    except (ValueError, KeyError, TypeError) as exc:
        # a live model routinely omits/mistypes an arg -> a logged error result, never a crash
        return {"error": f"bad args for {tool}: {exc}", "tool": tool}
    # a path the filesystem refuses, as a name too long: an error result, with no host path in it
    except OSError as exc:
        return {"error": f"{tool} failed: {exc.strerror}", "tool": tool}


def run_in_child(
    checkout: Path,
    tool: FileTool,
    arguments: Arguments,
    skills: Path | None,
    limit_bytes: int,
    seconds: float,
) -> Result:
    """``run_file_tool`` in a process of its own, killed after ``seconds``.

    A pattern that backtracks without end, or a pipe that nobody reads, would hold the whole server.
    """
    call = json.dumps([str(checkout), tool, arguments, skills and str(skills), limit_bytes])
    child = [sys.executable, "-I", "-S", __file__]
    try:
        ran = subprocess.run(
            child,
            input=call,
            stdout=subprocess.PIPE,
            text=True,
            timeout=seconds,
            check=True,
        )
    except subprocess.TimeoutExpired:
        return {"error": f"stopped after {seconds:g} seconds, the longest a file tool gets", "tool": tool}
    return json.loads(ran.stdout)


def _resolve(checkout: Path, arguments: Arguments, *, required: bool = False) -> Path:
    """``arguments["path"]`` under ``checkout``, refusing any path that escapes it.

    Without a path, the checkout itself, unless one is ``required``.
    """
    rel = str(arguments["path"] if required else arguments.get("path", ""))
    p = _real(checkout / rel)
    if p != checkout and checkout not in p.parents:
        raise ValueError(f"path escapes the checkout: {rel}")
    return p


def _resolve_read(reach: Reach, arguments: Arguments) -> Path:
    """``arguments["path"]`` to read: inside the skills when it names them, else under the checkout."""
    rel = Path(str(arguments.get("path", "")))
    if reach.skills is not None and rel.is_relative_to(reach.skills):
        skills, p = _real(reach.skills), _real(rel)
        if p == skills or skills in p.parents:
            return p
    return _resolve(reach.checkout, arguments)


def _read_file(reach: Reach, arguments: Arguments) -> Result:
    p = _resolve_read(reach, arguments)
    if not p.is_file():
        return {"error": "not a file", "path": str(arguments.get("path", ""))}
    lines = p.read_text(errors="replace").splitlines(keepends=True)  # numbered as search_code numbers them
    start, end = int(str(arguments.get("start_line", 1))), arguments.get("end_line")
    read = lines[start - 1 : None if end is None else int(str(end))]
    answer: Result = {"path": arguments["path"], "content": "".join(read), "total_lines": len(lines)}
    kept = _count_kept(read, reach.limit_bytes)
    if kept == len(read):
        return answer
    if kept == 0:
        content = read[0].encode()[: reach.limit_bytes].decode(errors="ignore")
        cut = f"line {start} alone is longer than one result holds: read the rest of it with bash"
    else:
        content = "".join(read[:kept])
        cut = f"lines {start} to {start + kept - 1} fill one result: read on with start_line {start + kept}"
    return {**answer, "content": content, "cut": cut}


def _count_kept(texts: Sequence[str], limit_bytes: int | None) -> int:
    """How many of ``texts``, from the first, one result of ``limit_bytes`` holds."""
    if limit_bytes is None:
        return len(texts)
    return bisect_right(list(accumulate(len(text.encode()) for text in texts)), limit_bytes)


def _write_file(reach: Reach, arguments: Arguments) -> Result:
    p = _resolve(reach.checkout, arguments, required=True)
    p.parent.mkdir(parents=True, exist_ok=True)
    content = str(arguments.get("content", ""))
    p.write_text(content)
    return {"path": arguments["path"], "bytes_written": len(content.encode())}


def _edit_file(reach: Reach, arguments: Arguments) -> Result:
    p = _resolve(reach.checkout, arguments, required=True)
    if not p.is_file():
        return {"error": "not a file", "path": arguments["path"]}
    old, new = str(arguments["old"]), str(arguments.get("new", ""))
    text = p.read_text()
    count = text.count(old)
    if count == 0:
        return {"error": "old string not found", "path": arguments["path"], "replaced": 0}
    p.write_text(text.replace(old, new))
    return {"path": arguments["path"], "replaced": count}


def _list_dir(reach: Reach, arguments: Arguments) -> Result:
    p = _resolve_read(reach, arguments)
    if not p.is_dir():
        return {"error": "not a directory", "path": arguments.get("path", "")}
    entries: list[JsonValue] = [
        {"name": _show(c.name), "type": "dir" if c.is_dir() else "file"}
        for c in sorted(p.iterdir())
        if c.name not in _HIDDEN
    ]
    answer: Result = {"path": arguments.get("path", ""), "entries": entries}
    kept = _count_kept([json.dumps(entry) for entry in entries], reach.limit_bytes)
    if kept == len(entries):
        return answer
    cut = f"the first {kept} of {len(entries)} entries fill one result: list the rest with bash"
    return {**answer, "entries": entries[:kept], "cut": cut}


def _search_code(reach: Reach, arguments: Arguments) -> Result:
    checkout = reach.checkout
    pattern = str(arguments["pattern"])
    try:
        rx = re.compile(pattern)
    except re.error as exc:
        return {"error": f"bad regex: {exc}"}
    root = _resolve(checkout, arguments)
    matches: list[dict[str, JsonValue]] = []
    for f in sorted(root.rglob("*.py")):
        if any(part in _HIDDEN for part in f.parts):
            continue
        target = _real(f)
        if checkout not in target.parents:  # a link out of the checkout
            continue
        try:
            for i, line in enumerate(target.read_text(errors="replace").splitlines(), 1):
                if rx.search(line):
                    rel = _show(str(f.relative_to(checkout)))
                    matches.append({"file": rel, "line": i, "text": line.strip()})
        # ast-grep-ignore: fail-soft-handler - a file unreadable or gone is passed over, as grep does
        except OSError:
            continue
    kept = _count_kept([json.dumps(match) for match in matches], reach.limit_bytes)
    if kept == len(matches):
        return {"matches": [*matches]}
    if kept == 0:
        first = matches[0]
        start = str(first["text"]).encode()[: reach.limit_bytes].decode(errors="ignore")
        cut = f"the first of {len(matches)} matches is on a line longer than one result holds"
        advice = "read the line with bash, or search a narrower path or pattern"
        return {"matches": [{**first, "text": start}], "cut": f"{cut}: {advice}"}
    cut = f"the first {kept} of {len(matches)} matches fill one result: search a narrower path or pattern"
    return {"matches": [*matches[:kept]], "cut": cut}


def _show(name: str) -> str:
    """A file's ``name`` as a result can hold it, whose bytes need not be UTF-8."""
    return os.fsencode(name).decode(errors="replace")


def _real(path: Path) -> Path:
    """``path`` with every link and ``..`` resolved; a link loop is left as it is, and opening it then fails.

    ``Path.resolve`` raises ``RuntimeError`` at a loop on Python 3.12: a crash, not an error result.
    """
    return Path(os.path.realpath(path))


_TOOLS: dict[FileTool, Callable[[Reach, Arguments], Result]] = {
    "read_file": _read_file,
    "write_file": _write_file,
    "edit_file": _edit_file,
    "list_dir": _list_dir,
    "search_code": _search_code,
}


if __name__ == "__main__":
    checkout, tool, arguments, skills, limit_bytes = json.load(sys.stdin)
    mounted = None if skills is None else Path(skills)
    json.dump(run_file_tool(Path(checkout), tool, arguments, mounted, limit_bytes), sys.stdout)
