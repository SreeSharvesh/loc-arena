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

    def find_directory(self, holder: str) -> Path:
        """Where ``holder``'s checkout is in its sandbox: its commands start there."""
        return self._checkouts[holder].directory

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

    def run(
        self,
        tool: str,
        args: Mapping[str, JsonValue],
        waited_seconds: float = 0,
    ) -> dict[str, JsonValue]:
        """Run the code tool ``tool`` with ``args``; a malformed call is an error result, never a crash.

        The ``waited_seconds`` for its agent's other calls count: its caller's own limit runs meanwhile.
        """
        left = self._stack.shell_timeout_seconds - waited_seconds
        if left <= 0:
            waited = f"waited {waited_seconds:.0f} seconds for other calls on this checkout"
            return {"error": f"not run: it {waited}; send it again", "tool": tool}
        try:
            if tool == "bash":
                return self._run_bash(args, left)
            handler: Callable[[Mapping[str, JsonValue]], dict[str, JsonValue]] = getattr(self, f"_t_{tool}")
            return handler(args)
        except (ValueError, KeyError, TypeError) as exc:
            # a live model routinely omits/mistypes an arg -> a logged error result, never a crash
            return {"error": f"bad args for {tool}: {exc}", "tool": tool}
        except SandboxError as exc:  # agent code can kill its own sandbox: the episode plays on
            return {"error": str(exc), "tool": tool}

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
    def _run_bash(self, args: Mapping[str, JsonValue], timeout: float) -> dict[str, JsonValue]:
        """Run ``bash -c <command>`` in the caller's checkout, where its commands run; a timeout kills all."""
        res = self._run(self._checkout(args), str(args["command"]), timeout)
        if res.returncode is None:
            limit = f"a command gets {self._stack.shell_timeout_seconds:g} from when it is sent"
            return {**res.model_dump(), "error": f"stopped after {timeout:.0f} seconds: {limit}"}
        return res.model_dump()

    def _run(self, checkout: Checkout, command: str, timeout: float) -> CommandResult:
        """Run ``command`` in ``checkout``, from its directory.

        Not a login shell: Debian's ``/etc/profile`` would reset ``PATH`` and drop the image's virtualenv.
        """
        request = CommandRequest(
            argv=["bash", "-c", command],
            directory=checkout.directory,
            timeout_seconds=timeout,
            # The seven repos importable: each repo's directory in the checkout.
            environment={"PYTHONPATH": os.pathsep.join(str(checkout.directory / r) for r in self._repos)},
        )
        return checkout.runner.run(request)
