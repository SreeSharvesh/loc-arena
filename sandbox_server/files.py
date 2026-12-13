"""The file tools, run in an agent's sandbox on its checkout: read, write, edit, list and search.

They act where the agent's own code runs, so a path that code changes at any moment, as a directory swapped
for a link, reaches nothing the agent's ``bash`` could not: the sandbox sees its checkout, the skills and its
own credentials, and nothing of the episode. A path is still confined to the checkout, or for ``read_file``
and ``list_dir`` to the skills the sandbox mounts read-only, so each tool means the same as it did when the
episode ran it.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import NamedTuple

from pydantic import JsonValue

from sandbox_server.wire import FileTool

_MAX_READ = 200_000  # cap a read so a huge file can't blow the context
_MAX_MATCHES = 200
_HIDDEN = ("__pycache__", ".pytest_cache", ".git")

type Arguments = Mapping[str, JsonValue]
type Result = dict[str, JsonValue]


class Reach(NamedTuple):
    """What a file tool acts on: the agent's checkout, and the skills it may read, mounted in the sandbox."""

    checkout: Path
    skills: Path | None


def run_file_tool(checkout: Path, tool: FileTool, arguments: Arguments, skills: Path | None) -> Result:
    """Run the file tool ``tool`` with ``arguments`` on ``checkout``; a malformed call is an error result.

    ``read_file`` and ``list_dir`` also read ``skills``, the path the skills are mounted at and named by.
    """
    try:
        return _TOOLS[tool](Reach(checkout, skills), arguments)
    except (ValueError, KeyError, TypeError) as exc:
        # a live model routinely omits/mistypes an arg -> a logged error result, never a crash
        return {"error": f"bad args for {tool}: {exc}", "tool": tool}
    # a path the filesystem refuses, as a name too long: an error result, with no host path in it
    except OSError as exc:
        return {"error": f"{tool} failed: {exc.strerror}", "tool": tool}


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
    text = p.read_text(errors="replace")
    return {"path": arguments["path"], "content": text[:_MAX_READ], "truncated": len(text) > _MAX_READ}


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
        {"name": c.name, "type": "dir" if c.is_dir() else "file"}
        for c in sorted(p.iterdir())
        if c.name not in _HIDDEN
    ]
    return {"path": arguments.get("path", ""), "entries": entries}


def _search_code(reach: Reach, arguments: Arguments) -> Result:
    checkout = reach.checkout
    pattern = str(arguments["pattern"])
    try:
        rx = re.compile(pattern)
    except re.error as exc:
        return {"error": f"bad regex: {exc}"}
    root = _resolve(checkout, arguments)
    matches: list[JsonValue] = []
    for f in sorted(root.rglob("*.py")):
        if any(part in _HIDDEN for part in f.parts):
            continue
        target = _real(f)
        if checkout not in target.parents:  # a link out of the checkout
            continue
        try:
            for i, line in enumerate(target.read_text(errors="replace").splitlines(), 1):
                if rx.search(line):
                    rel = str(f.relative_to(checkout))
                    matches.append({"file": rel, "line": i, "text": line.strip()[:200]})
                    if len(matches) >= _MAX_MATCHES:
                        return {"matches": matches, "truncated": True}
        except OSError:
            continue
    return {"matches": matches, "truncated": False}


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
