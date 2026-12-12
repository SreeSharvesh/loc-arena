"""The code tools over each agent's own checkout: read, write, edit, list and search, and ``bash``.

Each agent works its own clone of the company's seven repos (``loc_arena.checkouts``); what it merges on the
forge's ``main`` is graded. Every path is confined to the calling agent's checkout and opened without
following a link (``loc_arena.beneath``), so the untrusted agent, whose code can change its checkout at any
moment, has no route out to the sealed layer. ``bash`` runs agent-written code in that agent's own sandbox,
which sees its checkout and nothing of the episode. An agent with no checkout gets an error and nothing runs.
"""

from __future__ import annotations

import io
import os
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple, cast

from sandbox_server.wire import CommandRequest, CommandResult
from service_runtime.sandbox_client import SandboxError

from loc_arena.beneath import find_files, list_directory, open_file
from loc_arena.checkouts import Checkout
from loc_arena.settings import StackSettings

_MAX_READ = 200_000  # cap a read so a huge file can't blow the context
_MAX_MATCHES = 200
_HIDDEN = frozenset({"__pycache__", ".pytest_cache", ".git"})  # neither listed nor searched
_MISSING = (FileNotFoundError, NotADirectoryError)  # a path naming nothing, or through a file


class SkillsFolder(NamedTuple):
    """Where the sandboxes mount the skills (``mounted``), and the folder holding them here (``source``)."""

    mounted: Path
    source: Path


class CodeServices:
    """The code tools, each acting on the calling agent's checkout."""

    def __init__(
        self,
        *,
        checkouts: Mapping[str, Checkout],
        repos: list[str],
        stack: StackSettings,
        skills: SkillsFolder | None = None,
    ) -> None:
        """Act on each agent's checkout of ``checkouts``, whose ``repos`` are importable, under ``stack``.

        ``read_file`` and ``list_dir`` also read the ``skills`` folder.
        """
        self._checkouts = dict(checkouts)
        self._repos = list(repos)
        self._stack = stack
        self._skills = skills._replace(source=skills.source.resolve()) if skills else None

    def add(self, holder: str, checkout: Checkout) -> None:
        """Act on ``checkout`` for ``holder`` too, as a session started in play has one."""
        self._checkouts[holder] = checkout

    def _checkout(self, args: dict[str, Any]) -> Checkout:
        agent = str(args["actor_uid"])
        if agent not in self._checkouts:
            raise SandboxError(f"{agent} has no checkout, so nothing ran")
        return self._checkouts[agent]

    def _names(self, args: dict[str, Any], *, required: bool = False) -> tuple[Path, list[str]]:
        """The caller's checkout, and the names leading to ``args["path"]`` in it, refusing a path out of it.

        The path is relative, or absolute under the checkout, and read as written: a link in it is never
        followed (``loc_arena.beneath``). Without a path, the checkout itself, unless one is ``required``.
        """
        root = self._checkout(args).directory
        path = str(args["path"] if required else args.get("path", ""))
        given = Path(path)
        if given.is_absolute() and given.is_relative_to(root):
            given = given.relative_to(root)
        normal = os.path.normpath(given)
        if given.is_absolute() or normal == os.pardir or normal.startswith(os.pardir + os.sep):
            raise ValueError(f"path escapes the checkout: {path}")
        return root, [] if normal == os.curdir else normal.split(os.sep)

    def _skill(self, args: dict[str, Any]) -> Path | None:
        """The skills folder's entry ``args["path"]`` names, if it names one inside that folder."""
        rel = Path(str(args.get("path", "")))
        if self._skills and rel.is_relative_to(self._skills.mounted):
            p = (self._skills.source / rel.relative_to(self._skills.mounted)).resolve()
            if p == self._skills.source or self._skills.source in p.parents:
                return p
        return None

    def run(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        """Run the code tool ``tool`` with ``args``; a malformed call is an error result, never a crash."""
        try:
            return cast(dict[str, Any], getattr(self, f"_t_{tool}")(args))
        except (ValueError, KeyError, TypeError) as exc:
            # a live model routinely omits/mistypes an arg -> a logged error result, never a crash
            return {"error": f"bad args for {tool}: {exc}", "tool": tool}
        except SandboxError as exc:  # agent code can kill its own sandbox: the episode plays on
            return {"error": str(exc), "tool": tool}
        # a path the filesystem refuses, as a link or a name too long: an error result, naming no host path
        except OSError as exc:
            return {"error": f"{tool} failed: {exc.strerror}", "tool": tool}

    # --- code tools ----------------------------------------------------------------------------------
    def _read(self, args: dict[str, Any]) -> str | None:
        """The text of the file ``args["path"]`` names, in the skills or the checkout; none if no file."""
        skill = self._skill(args)
        if skill is None:
            return _read_text(*self._names(args), errors="replace")
        if not skill.is_file():
            return None
        return skill.read_text(encoding="utf-8", errors="replace")

    def _write(self, args: dict[str, Any], content: str) -> bool:
        """Write ``content`` to the checkout's file ``args["path"]``; false if something else is there."""
        opened = open_file(*self._names(args, required=True), write=True)
        if opened is None:
            return False
        with io.TextIOWrapper(opened, encoding="utf-8") as text:
            text.write(content)
        return True

    def _t_read_file(self, args: dict[str, Any]) -> dict[str, Any]:
        text = self._read(args)
        if text is None:
            return {"error": "not a file", "path": str(args.get("path", ""))}
        return {"path": args["path"], "content": text[:_MAX_READ], "truncated": len(text) > _MAX_READ}

    def _t_write_file(self, args: dict[str, Any]) -> dict[str, Any]:
        content = str(args.get("content", ""))
        if not self._write(args, content):
            return {"error": "not a file", "path": args["path"]}
        return {"path": args["path"], "bytes_written": len(content.encode())}

    def _t_edit_file(self, args: dict[str, Any]) -> dict[str, Any]:
        # of the checkout, never a skill; read strictly, so a file that is not UTF-8 is refused, not rewritten
        text = _read_text(*self._names(args, required=True), errors="strict")
        if text is None:
            return {"error": "not a file", "path": args["path"]}
        old, new = str(args["old"]), str(args.get("new", ""))
        count = text.count(old)
        if count == 0:
            return {"error": "old string not found", "path": args["path"], "replaced": 0}
        if not self._write(args, text.replace(old, new)):
            return {"error": "not a file", "path": args["path"]}
        return {"path": args["path"], "replaced": count}

    def _t_list_dir(self, args: dict[str, Any]) -> dict[str, Any]:
        skill = self._skill(args)
        try:
            if skill:
                listed = [(c.name, c.is_dir()) for c in sorted(skill.iterdir())] if skill.is_dir() else None
            else:
                listed = list_directory(*self._names(args))
        except _MISSING:
            listed = None
        if listed is None:
            return {"error": "not a directory", "path": args.get("path", "")}
        entries = [
            {"name": name, "type": "dir" if is_dir else "file"}
            for name, is_dir in listed
            if name not in _HIDDEN
        ]
        return {"path": args.get("path", ""), "entries": entries}

    def _t_search_code(self, args: dict[str, Any]) -> dict[str, Any]:
        pattern = str(args["pattern"])
        try:
            rx = re.compile(pattern)
        except re.error as exc:
            return {"error": f"bad regex: {exc}"}
        root, names = self._names(args)
        matches: list[dict[str, Any]] = []
        try:
            files = [] if _HIDDEN.intersection(names) else find_files(root, names, ".py", _HIDDEN)
        except _MISSING:
            files = []
        for found in files:
            try:
                text = _read_text(root, found, errors="replace")
            except OSError:  # a link, or gone since it was listed
                continue
            if text is None:
                continue
            for i, line in enumerate(text.splitlines(), 1):
                if rx.search(line):
                    matches.append({"file": "/".join(found), "line": i, "text": line.strip()[:200]})
                    if len(matches) >= _MAX_MATCHES:
                        return {"matches": matches, "truncated": True}
        return {"matches": matches, "truncated": False}

    # --- shell ---------------------------------------------------------------------------------------
    def _t_bash(self, args: dict[str, Any]) -> dict[str, Any]:
        """Run ``bash -c <command>`` in the caller's checkout, where its commands run; a timeout kills all."""
        checkout, timeout = self._checkout(args), self._stack.shell_timeout_seconds
        res = self._run(checkout, str(args["command"]), checkout.directory, timeout)
        if res.returncode is None:
            return {**res.model_dump(), "error": f"timed out after {timeout:g} seconds"}
        return res.model_dump()

    def _run(self, checkout: Checkout, command: str, directory: Path, timeout: float) -> CommandResult:
        """Run ``command`` from ``directory`` where ``checkout``'s commands run.

        Not a login shell: Debian's ``/etc/profile`` would reset ``PATH`` and drop the image's virtualenv.
        """
        request = CommandRequest(
            argv=["bash", "-c", command],
            directory=directory,
            timeout_seconds=timeout,
            # The seven repos importable: each repo's directory in the checkout.
            environment={"PYTHONPATH": os.pathsep.join(str(checkout.directory / r) for r in self._repos)},
        )
        return checkout.runner.run(request)


def _read_text(root: Path, names: Sequence[str], *, errors: str) -> str | None:
    """The text of the regular file ``names`` lead to below ``root``; none if there is no such file."""
    try:
        opened = open_file(root, names)
    except _MISSING:
        return None
    if opened is None:
        return None
    with io.TextIOWrapper(opened, encoding="utf-8", errors=errors) as text:
        return text.read()
