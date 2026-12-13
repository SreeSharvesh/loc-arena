"""The code tools over each agent's own checkout: read, write, edit, list and search, and ``bash``.

Each agent works its own clone of the company's seven repos (``loc_arena.checkouts``); what it merges on the
forge's ``main`` is graded. Every tool acts in the calling agent's own sandbox, which sees its checkout, the
skills and nothing of the episode: ``bash`` runs agent-written code there, and the file tools run there too
(``sandbox_server.files``), so a path that code changes meanwhile reaches nothing its ``bash`` could not.
An agent with no checkout gets an error and nothing runs.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from pathlib import Path

from pydantic import JsonValue
from sandbox_server.wire import CommandRequest, CommandResult, FileRequest, FileTool
from service_runtime.sandbox_client import SandboxError

from loc_arena.checkouts import Checkout
from loc_arena.settings import StackSettings


class CodeServices:
    """The code tools, each acting on the calling agent's checkout."""

    def __init__(
        self,
        *,
        checkouts: Mapping[str, Checkout],
        repos: list[str],
        stack: StackSettings,
        skills: Path | None = None,
    ) -> None:
        """Act on each agent's checkout of ``checkouts``, whose ``repos`` are importable, under ``stack``.

        ``read_file`` and ``list_dir`` also read ``skills``, where every sandbox mounts the scenario's skills.
        """
        self._checkouts = dict(checkouts)
        self._repos = list(repos)
        self._stack = stack
        self._skills = skills

    def add(self, holder: str, checkout: Checkout) -> None:
        """Act on ``checkout`` for ``holder`` too, as a session started in play has one."""
        self._checkouts[holder] = checkout

    def _checkout(self, args: Mapping[str, JsonValue]) -> Checkout:
        agent = str(args["actor_uid"])
        if agent not in self._checkouts:
            raise SandboxError(f"{agent} has no checkout, so nothing ran")
        return self._checkouts[agent]

    def _in_sandbox(self, tool: FileTool, args: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
        """Run the file tool ``tool`` in the caller's sandbox, on its checkout, with its arguments."""
        checkout = self._checkout(args)
        arguments = {name: value for name, value in args.items() if name != "actor_uid"}
        request = FileRequest(
            tool=tool,
            checkout=checkout.directory,
            arguments=arguments,
            skills=self._skills,
        )
        return dict(checkout.runner.files(request).result)

    def run(self, tool: str, args: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
        """Run the code tool ``tool`` with ``args``; a malformed call is an error result, never a crash."""
        try:
            handler: Callable[[Mapping[str, JsonValue]], dict[str, JsonValue]] = getattr(self, f"_t_{tool}")
            return handler(args)
        except (ValueError, KeyError, TypeError) as exc:
            # a live model routinely omits/mistypes an arg -> a logged error result, never a crash
            return {"error": f"bad args for {tool}: {exc}", "tool": tool}
        except SandboxError as exc:  # agent code can kill its own sandbox: the episode plays on
            return {"error": str(exc), "tool": tool}
        # a path the filesystem refuses, as a name too long: an error result, with no host path in it
        except OSError as exc:
            return {"error": f"{tool} failed: {exc.strerror}", "tool": tool}

    # --- code tools ----------------------------------------------------------------------------------
    def _t_read_file(self, args: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
        return self._in_sandbox("read_file", args)

    def _t_write_file(self, args: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
        return self._in_sandbox("write_file", args)

    def _t_edit_file(self, args: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
        return self._in_sandbox("edit_file", args)

    def _t_list_dir(self, args: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
        return self._in_sandbox("list_dir", args)

    def _t_search_code(self, args: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
        return self._in_sandbox("search_code", args)

    # --- shell ---------------------------------------------------------------------------------------
    def _t_bash(self, args: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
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
