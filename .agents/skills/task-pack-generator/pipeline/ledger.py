"""Every dollar the pipeline spends, with its source, and the harnesses' own figures it books."""

import json
import threading
import time
from pathlib import Path


class Ledger:
    """The pipeline's spending in `<root>/ledger.json`.

    No new work starts at `stop`, or when its worst case could pass `cap`, or while `<root>/STOP` exists.
    """

    def __init__(self, root: Path, cap: float, stop: float) -> None:
        """Keep the ledger of the work folder `root`."""
        self.path, self.stopfile, self.cap, self.stop = root / "ledger.json", root / "STOP", cap, stop
        self.lock = threading.Lock()

    def entries(self) -> list[dict[str, str | float]]:
        """Every booking so far."""
        return json.loads(self.path.read_text()) if self.path.exists() else []

    def total(self) -> float:
        """The dollars booked so far."""
        return round(sum(float(entry["usd"]) for entry in self.entries()), 4)

    def add(self, pack: str, phase: str, usd: float, source: str) -> None:
        """Book `usd` dollars a pack's phase spent, with where the figure comes from."""
        with self.lock:
            at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            entry = {"pack": pack, "phase": phase, "usd": round(usd, 6), "source": source, "at": at}
            self.path.write_text(json.dumps([*self.entries(), entry], indent=1))

    def allows(self, worst: float = 0.0) -> bool:
        """Whether work that may spend `worst` dollars can start."""
        total = self.total()
        return not self.stopfile.exists() and total < self.stop and total + worst <= self.cap


def pi_cost(sessions: Path) -> float:
    """The dollars OpenRouter reported for every assistant message of the pi sessions in a folder."""
    total = 0.0
    for session in sessions.glob("*.jsonl"):
        for line in session.read_text().splitlines():
            message = json.loads(line).get("message") or {}
            if message.get("role") == "assistant":
                total += ((message.get("usage") or {}).get("cost") or {}).get("total", 0)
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
