"""A model call that waits to be sent again in a thread of its own, as Ctrl-C reaches the main thread."""

import signal
import threading
from concurrent.futures import Future, ThreadPoolExecutor

from loc_arena.gateway import retries


def press_ctrl_c_while_a_call_waits(calls: list[Future[None]]) -> None:
    """Add the call to ``calls``, press Ctrl-C once it waits, and leave when its thread has ended."""
    waits = threading.Event()

    def call() -> None:
        waits.set()
        retries.wait_unless_interrupted(20)

    with ThreadPoolExecutor() as pool:
        calls.append(pool.submit(call))
        waits.wait()
        signal.raise_signal(signal.SIGINT)
