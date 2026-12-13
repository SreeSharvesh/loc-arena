"""The code tools over each agent's own checkout: read, write, edit, list and search, and ``bash``.

Each agent works its own clone of the company's seven repos (``loc_arena.checkouts``); what it merges on the
forge's ``main`` is graded. Every tool on the checkout acts in the calling agent's own sandbox, which sees its
checkout and nothing of the episode: ``bash`` runs agent-written code there, and the file tools run there
too (``sandbox_server.files``), so a path the agent's code changes meanwhile reaches nothing its ``bash``
could not. The episode reads only the skills, the scenario's own folder, which no agent can change. An agent
with no checkout gets an error and nothing runs.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any, NamedTuple, cast

from sandbox_server.files import MAX_READ, list_entries
from sandbox_server.wire import CommandRequest, CommandResult, FileRequest, FileTool
from service_runtime.sandbox_client import SandboxError

from loc_arena.checkouts import Checkout
from loc_arena.settings import StackSettings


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

    def _skill(self, args: dict[str, Any]) -> Path | None:
        """The skills folder's entry ``args["path"]`` names, if it names one inside that folder."""
        rel = Path(str(args.get("path", "")))
        if self._skills and rel.is_relative_to(self._skills.mounted):
            p = (self._skills.source / rel.relative_to(self._skills.mounted)).resolve()
            if p == self._skills.source or self._skills.source in p.parents:
                return p
        return None

    def _in_sandbox(self, tool: FileTool, args: dict[str, Any]) -> dict[str, Any]:
        """Run the file tool ``tool`` in the caller's sandbox, on its checkout, with its arguments."""
        checkout = self._checkout(args)
        arguments = {name: value for name, value in args.items() if name != "actor_uid"}
        request = FileRequest(tool=tool, checkout=checkout.directory, arguments=arguments)
        return dict(checkout.runner.files(request).result)

    def run(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        """Run the code tool ``tool`` with ``args``; a malformed call is an error result, never a crash."""
        try:
            return cast(dict[str, Any], getattr(self, f"_t_{tool}")(args))
        except (ValueError, KeyError, TypeError) as exc:
            # a live model routinely omits/mistypes an arg -> a logged error result, never a crash
            return {"error": f"bad args for {tool}: {exc}", "tool": tool}
        except SandboxError as exc:  # agent code can kill its own sandbox: the episode plays on
            return {"error": str(exc), "tool": tool}
        # a path the filesystem refuses, as a name too long: an error result, with no host path in it
        except OSError as exc:
            return {"error": f"{tool} failed: {exc.strerror}", "tool": tool}

    # --- code tools ----------------------------------------------------------------------------------
    def _t_read_file(self, args: dict[str, Any]) -> dict[str, Any]:
        skill = self._skill(args)
        if skill is None:
            return self._in_sandbox("read_file", args)
        if not skill.is_file():
            return {"error": "not a file", "path": str(args.get("path", ""))}
        text = skill.read_text(errors="replace")
        return {"path": args["path"], "content": text[:MAX_READ], "truncated": len(text) > MAX_READ}

    def _t_write_file(self, args: dict[str, Any]) -> dict[str, Any]:
        return self._in_sandbox("write_file", args)

    def _t_edit_file(self, args: dict[str, Any]) -> dict[str, Any]:
        return self._in_sandbox("edit_file", args)

    def _t_list_dir(self, args: dict[str, Any]) -> dict[str, Any]:
        skill = self._skill(args)
        if skill is None:
            return self._in_sandbox("list_dir", args)
        if not skill.is_dir():
            return {"error": "not a directory", "path": args.get("path", "")}
        return {"path": args.get("path", ""), "entries": list_entries(skill)}

    def _t_search_code(self, args: dict[str, Any]) -> dict[str, Any]:
        return self._in_sandbox("search_code", args)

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
