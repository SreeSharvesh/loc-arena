"""The harness's own readiness polls, for what no compose healthcheck covers."""

from __future__ import annotations

from collections.abc import Callable

import tenacity


def poll_until_ready[T](
    probe: Callable[[], T],
    ready: Callable[[T], bool],
    *,
    interval_seconds: float,
    seconds: float,
) -> T:
    """``probe``'s first result that is ``ready``, probed every ``interval_seconds``; else its last one.

    It probes at least once, and not again once ``seconds`` have passed. What ``probe`` raises is raised.
    """
    return tenacity.Retrying(
        stop=tenacity.stop_after_delay(seconds),
        wait=tenacity.wait_fixed(interval_seconds),
        retry=tenacity.retry_if_result(lambda result: not ready(result)),
        retry_error_callback=lambda state: state.outcome.result() if state.outcome else None,
    )(probe)
