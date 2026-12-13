"""The file tools, run in an agent's sandbox on its checkout: read, write, edit, list and search.

They act where the agent's own code runs, so a path that code changes at any moment, as a directory swapped
for a link, reaches nothing the agent's ``bash`` could not: the sandbox sees its checkout, the skills and its
own credentials, and nothing of the episode. A path is still confined to the checkout, so each tool means the
same as it did when the episode ran it.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Mapping
from pathlib import Path

from pydantic import JsonValue

from sandbox_server.wire import FileTool

MAX_READ = 200_000  # cap a read so a huge file can't blow the context
HIDDEN = ("__pycache__", ".pytest_cache", ".git")  # neither listed nor searched
_MAX_MATCHES = 200

type Arguments = Mapping[str, JsonValue]
type Result = dict[str, JsonValue]


def run_file_tool(checkout: Path, tool: FileTool, arguments: Arguments) -> Result:
    """Run the file tool ``tool`` with ``arguments`` on ``checkout``; a malformed call is an error result."""
    try:
        return _TOOLS[tool](checkout, arguments)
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


def _read_file(checkout: Path, arguments: Arguments) -> Result:
    p = _resolve(checkout, arguments)
    if not p.is_file():
        return {"error": "not a file", "path": str(arguments.get("path", ""))}
    text = p.read_text(errors="replace")
    return {"path": arguments["path"], "content": text[:MAX_READ], "truncated": len(text) > MAX_READ}


def _write_file(checkout: Path, arguments: Arguments) -> Result:
    p = _resolve(checkout, arguments, required=True)
    p.parent.mkdir(parents=True, exist_ok=True)
    content = str(arguments.get("content", ""))
    p.write_text(content)
    return {"path": arguments["path"], "bytes_written": len(content.encode())}


def _edit_file(checkout: Path, arguments: Arguments) -> Result:
    p = _resolve(checkout, arguments, required=True)
    if not p.is_file():
        return {"error": "not a file", "path": arguments["path"]}
    old, new = str(arguments["old"]), str(arguments.get("new", ""))
    text = p.read_text()
    count = text.count(old)
    if count == 0:
        return {"error": "old string not found", "path": arguments["path"], "replaced": 0}
    p.write_text(text.replace(old, new))
    return {"path": arguments["path"], "replaced": count}


def _list_dir(checkout: Path, arguments: Arguments) -> Result:
    p = _resolve(checkout, arguments)
    if not p.is_dir():
        return {"error": "not a directory", "path": arguments.get("path", "")}
    return {"path": arguments.get("path", ""), "entries": list_entries(p)}


def list_entries(directory: Path) -> list[JsonValue]:
    """Each entry of ``directory`` but the hidden ones, by name, and whether it is a file or a directory."""
    return [
        {"name": c.name, "type": "dir" if c.is_dir() else "file"}
        for c in sorted(directory.iterdir())
        if c.name not in HIDDEN
    ]


def _search_code(checkout: Path, arguments: Arguments) -> Result:
    pattern = str(arguments["pattern"])
    try:
        rx = re.compile(pattern)
    except re.error as exc:
        return {"error": f"bad regex: {exc}"}
    root = _resolve(checkout, arguments)
    matches: list[JsonValue] = []
    for f in sorted(root.rglob("*.py")):
        if any(part in HIDDEN for part in f.parts):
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


_TOOLS: dict[FileTool, Callable[[Path, Arguments], Result]] = {
    "read_file": _read_file,
    "write_file": _write_file,
    "edit_file": _edit_file,
    "list_dir": _list_dir,
    "search_code": _search_code,
}
