"""What tests of the agents service's executions share: a runner whose agent ends at once."""

from __future__ import annotations

from meridian_controlplane.agents import RunnerResult

ENDED = RunnerResult(returncode=0, stdout="", stderr="")


class IdleRunner:
    """A runner on which every command exits 0 at once and says nothing."""

    name = "runner-1"

    def run(self, argv: list[str], environment: dict[str, str], timeout_seconds: float) -> RunnerResult:
        return ENDED

    def end_processes(self, timeout_seconds: float) -> None: ...

    def checkpoint(self, timeout_seconds: float) -> RunnerResult:
        return ENDED

    def restore(self, checkpoint: str, timeout_seconds: float) -> RunnerResult:
        return ENDED

    def reset(self) -> None: ...
