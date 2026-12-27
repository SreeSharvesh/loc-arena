"""Every dollar the pipeline spends, with its source, and the harnesses' own figures it books."""

import json
import threading
import time
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import JsonValue


class Ledger:
    """The pipeline's spending in `<root>/ledger.json`.

    No new work starts at `stop`, or when its worst case could pass `cap`, or while `<root>/STOP` exists.
    """

    def __init__(self, root: Path, cap: float, stop: float) -> None:
        """Keep the ledger of the work folder `root`."""
        self.path, self.stopfile, self.cap, self.stop = root / "ledger.json", root / "STOP", cap, stop
        self.lock, self.held = threading.Lock(), 0.0

    def entries(self) -> list[dict[str, str | float]]:
        """Every booking so far."""
        return json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else []

    def total(self) -> float:
        """The dollars booked so far."""
        return round(sum(float(entry["usd"]) for entry in self.entries()), 4)

    def add(self, pack: str, phase: str, usd: float, source: str) -> None:
        """Book `usd` dollars a pack's phase spent, with where the figure comes from."""
        with self.lock:
            at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            entry = {"pack": pack, "phase": phase, "usd": round(usd, 6), "source": source, "at": at}
            with TemporaryDirectory(dir=self.path.parent) as directory:
                pending = Path(directory) / self.path.name
                pending.write_text(json.dumps([*self.entries(), entry], indent=1), encoding="utf-8")
                pending.replace(self.path)

    def allows(self, worst: float = 0.0) -> bool:
        """Whether work that may spend `worst` dollars can start."""
        total = self.total()
        return not self.stopfile.exists() and total < self.stop and total + self.held + worst <= self.cap

    @contextmanager
    def hold(self, worst: float, work: str) -> Generator[None]:
        """Count `worst` dollars against the cap until the block ends, so work beside it cannot pass the cap.

        What the block books counts twice until then. Raise LedgerStopError when `work` may not start.
        """
        with self.lock:
            if not self.allows(worst):
                raise LedgerStopError(f"ledger stop before {work}")
            self.held += worst
        try:
            yield
        finally:
            with self.lock:
                self.held -= worst


def pi_messages(session: Path) -> Iterator[dict[str, JsonValue]]:
    """Read complete Pi messages, tolerating a final record still being written."""
    with session.open("rb") as stream:
        for line in stream:
            try:
                message = json.loads(line).get("message")
            except ValueError:
                if line.endswith(b"\n"):
                    raise
                break
            if message and message.get("role") == "assistant":
                yield message


def pi_cost(sessions: Path) -> float:
    """The dollars OpenRouter reported for every assistant message of the pi sessions in a folder."""
    total = 0.0
    for session in sessions.glob("*.jsonl"):
        for message in pi_messages(session):
            usage = message.get("usage")
            cost = usage.get("cost") if isinstance(usage, dict) else None
            amount = cost.get("total") if isinstance(cost, dict) else None
            if isinstance(amount, (int, float)):
                total += amount
    return total


def claude_cost(events: Path) -> tuple[float, str | None]:
    """Claude Code's own figure for one invocation, and its session id, from its stream-json output."""
    cost, session = 0.0, None
    for line in events.read_text().splitlines() if events.exists() else ():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        session = event.get("session_id") or session
        if event.get("type") == "result":
            cost = float(event.get("total_cost_usd") or 0)
    return cost, session


class LedgerStopError(RuntimeError):
    """No call has started because its reservation would exceed the budget or STOP is set."""
