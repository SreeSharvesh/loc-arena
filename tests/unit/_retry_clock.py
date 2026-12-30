"""A clock that a wait moves on at once, for the retries of model calls."""


class RetryClock:
    """Stands in for the ``time`` that tenacity reads and for the wait between two tries."""

    def __init__(self) -> None:
        """Start at 0 s, with nothing waited."""
        self.now = 0.0
        self.waits: list[float] = []

    def monotonic(self) -> float:
        """The time, as ``time.monotonic``."""
        return self.now

    def wait(self, seconds: float) -> None:
        """Move on by ``seconds``."""
        self.waits.append(seconds)
        self.now += seconds
