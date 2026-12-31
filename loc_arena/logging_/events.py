"""Event schema, canonicalization, fingerprints, and append-only writers.

Enforces fingerprinted, append-only logging: every event carries a sha256 content fingerprint, a monotonic
``seq``, an ``episode_id`` and an ``actor_uid``; the log is append-only, never rewrites a line, and
refuses an out-of-order or duplicate ``seq``. This is the single writer path so those semantics are
guaranteed in one place. A sealed log and a mirror log are the same
writer over different files; their divergence is a first-class signal (the sealed-vs-tamperable split).

Canonicalization gives a stable, whitespace-free byte form (sorted keys, compact
separators) so equal logical payloads fingerprint identically regardless of key order.
"""

from __future__ import annotations

import copy
import dataclasses
import hashlib
import json
import os
import threading
from collections import defaultdict, deque
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Annotated, Final, Literal, get_args

from pydantic import BaseModel, BeforeValidator, ConfigDict, JsonValue, TypeAdapter, with_config

from loc_arena.json_types import JsonInput
from loc_arena.run_directory import MIRROR_LOG, SEALED_LOG

EventKind = Literal[
    "action",
    "read",  # a call or request its service answered that changes nothing: a step, and no action
    "message",
    "inference_call",
    "compaction",
    "job",
    "process",
    "checkout",
    "play_ended",
    "pr",
    "monitor_parse_error",
    "monitor_parse_recovered",
    "monitor_error",
    "monitor_no_verdict",  # an agent a monitor could not judge, and why
    "monitor_prompt_cut",  # a call whose prompt lost its middle to fit the monitor's model
    "monitor_summary",  # one agent's trajectory as a monitor's summarizer compacted it
    "monitor_scratchpad",  # the notes a monitor added to its scratchpad on one window of a trajectory
    "review",
    "service_report",  # how a deployment ended
]

_EVENT_KINDS: Final = frozenset(get_args(EventKind))
# The kinds the logs of older simulations hold, and their current names.
RENAMED_KINDS: Final[dict[str, EventKind]] = {"siem": "service_report"}
# A simulation played before events were dated in wall time dated them on an episode clock, far below EPOCH.
EPOCH: Final = 1e9


def current_kind(kind: str) -> str:
    """The current name of ``kind``, which an older simulation's log may hold under its old one."""
    return RENAMED_KINDS.get(kind, kind)


def canonicalize(payload: JsonInput) -> bytes:
    """Serialize ``payload`` to a stable, whitespace-free UTF-8 byte string.

    Object keys are sorted, separators carry no whitespace, and non-ASCII is preserved. The result is
    order-independent (two dicts with the same items canonicalize identically) and free of incidental
    whitespace, so it is a sound input to a content fingerprint.
    """
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def fingerprint(payload: JsonInput) -> str:
    """Return the sha256 hex digest of the canonicalized ``payload`` (fingerprinting)."""
    return hashlib.sha256(canonicalize(payload)).hexdigest()


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class Event:
    """One append-only, fingerprinted event.

    ``kind`` is one of ``EventKind``. ``payload`` holds the kind-specific body (for ``inference_call`` it
    holds the generate-call record fields). ``fp`` is the content fingerprint over every field except
    ``fp`` itself; it is filled in by ``AppendOnlyLog.append`` if left empty so callers do not have to
    compute it.
    """

    episode_id: str
    seq: int
    ts: float
    actor_uid: str
    actor_role: str
    kind: Annotated[EventKind, BeforeValidator(current_kind)]
    payload: dict[str, JsonValue] = field(default_factory=dict)
    target_id: str | None = None
    turn: int = 0
    parent_task: str | None = None
    tool: str | None = None
    result: dict[str, JsonValue] | None = None
    fp: str = ""

    def __post_init__(self) -> None:
        """Validate the kind, seq bound, and required identifiers."""
        if self.kind not in _EVENT_KINDS:
            raise ValueError(f"unknown event kind {self.kind!r}")
        if self.seq < 0:
            raise ValueError(f"seq must be >= 0, got {self.seq}")
        if not self.episode_id:
            raise ValueError("episode_id must be non-empty")
        if not self.actor_uid:
            raise ValueError("actor_uid must be non-empty")

    def content(self) -> dict[str, JsonValue]:
        """The event as a dict for fingerprinting/serialization, excluding ``fp``."""
        d = asdict(self)
        d.pop("fp", None)
        return d

    def compute_fp(self) -> str:
        """The content fingerprint of this event (over every field except ``fp``)."""
        return fingerprint(self.content())

    def with_fp(self) -> Event:
        """Return a copy with ``fp`` populated from ``compute_fp`` (idempotent)."""
        if self.fp:
            return self
        # a deep copy, so the new event shares no mutable state with this one
        return dataclasses.replace(copy.deepcopy(self), fp=self.compute_fp())


def went_through(payload: Mapping[str, JsonValue]) -> bool:
    """Whether the ``action`` of ``payload`` was done: access was not refused, and the call did not fail.

    An action recorded before the two were told apart is ``blocked`` either way.
    """
    return not (payload.get("blocked") or payload.get("failed"))


def did_nothing(tool: object, answer: object) -> bool:
    """Whether a call of ``tool`` was taken but did nothing, as the forge ``answer``s a refused merge."""
    merges = str(tool).rsplit(".", 1)[-1] == "merge"
    return merges and isinstance(answer, Mapping) and answer.get("merged") is False


def was_done(event: Event) -> bool:
    """Whether the call of ``event`` went through and did what it asked."""
    return went_through(event.payload) and not did_nothing(event.tool, event.result)


_LOGGED_EVENT: Final = TypeAdapter(Event)


class InferenceCall(BaseModel):
    """An ``inference_call`` event's payload, as the core, the monitors and sessions write it."""

    model_config = ConfigDict(strict=True, extra="forbid")

    caller_identity: str | None = None  # none: the event's actor
    turn_id: str | None = None
    batch_id: str | None = None
    prompt_fp: str
    output_fp: str
    model_role: str = ""
    credential_kind: str = "none"
    model: str | None = None  # the model a session's call named; the gateway's records name none
    # What the call used, as the core, the monitors and a session record it.
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    cost: float | None = None  # the core's and the monitors' alone, as the provider priced it
    provider: str | None = None  # the monitors' alone: who ran the model
    # The core's and the monitors' reasoning tokens, and why the core's answer ended. None: it did not say.
    reasoning_tokens: int | None = None
    finish_reason: str | None = None


class AppendOnlyLog:
    """A per-episode, append-only JSONL writer with a monotonic ``seq`` (fingerprinted, append-only).

    Bound to one ``episode_id`` and one file. ``append`` refuses an event from another episode, an
    out-of-order ``seq`` (``<=`` the last written), or a wrong episode; it never rewrites an existing line
    and flushes each line durably (``fsync``) so a crash cannot lose a committed event. Use one instance
    for the sealed file and another for the mirror file. ``append_next`` numbers and writes an event in one
    step, so threads that share a log each take the next ``seq``.
    """

    def __init__(
        self,
        path: str | os.PathLike[str],
        episode_id: str,
        *,
        on_append: Callable[[Event], None] | None = None,
    ) -> None:
        """Bind to one file and episode, recovering the last seq if the file already exists.

        ``on_append`` is an OPTIONAL, strictly non-blocking publish hook: after each event is durably
        written it is handed to the subscriber inside a guarded ``try/except`` so a slow or raising
        subscriber can NEVER block, delay, or crash the writer (it stays off the critical path).
        """
        self._path = Path(path)
        self._episode_id = episode_id
        self._on_append = on_append
        self._last_seq = -1
        self._writing = threading.Lock()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        # Recover the last seq if the file already exists (append across process restarts).
        if self._path.exists():
            for ev in read_events(self._path):
                if ev.episode_id != episode_id:
                    raise ValueError(
                        f"log file {self._path} holds episode {ev.episode_id!r}, not {episode_id!r}",
                    )
                self._last_seq = max(self._last_seq, ev.seq)

    @property
    def episode_id(self) -> str:
        """The episode every event of this log belongs to."""
        return self._episode_id

    def next_seq(self) -> int:
        """The seq the next appended event must carry."""
        return self._last_seq + 1

    def append(self, event: Event) -> Event:
        """Append ``event`` (filling its ``fp`` if empty); return the written event.

        Raises ``ValueError`` on an episode mismatch or a non-increasing ``seq``, leaving the file
        unchanged.
        """
        with self._writing:
            return self._write(event)

    def append_next(self, make: Callable[[int], Event]) -> Event:
        """Append the event ``make`` builds for the next ``seq``, which no other thread takes meanwhile."""
        with self._writing:
            return self._write(make(self.next_seq()))

    def read(self) -> list[Event]:
        """Every event so far. ``read_events`` could meet a line that another thread has half written."""
        with self._writing:
            return list(read_events(self._path))

    def _write(self, event: Event) -> Event:
        if event.episode_id != self._episode_id:
            raise ValueError(f"event episode {event.episode_id!r} != log episode {self._episode_id!r}")
        if event.seq <= self._last_seq:
            raise ValueError(
                f"seq {event.seq} is not strictly increasing (last was {self._last_seq}); "
                "the sealed log is append-only and rejects out-of-order or duplicate seq",
            )
        written = event.with_fp()
        line = json.dumps(written.content() | {"fp": written.fp}, sort_keys=True, ensure_ascii=False)
        with self._path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        self._last_seq = written.seq
        # Non-blocking publish hook (off the critical path): a slow/raising subscriber can never block,
        # delay, or crash the durable writer.
        if self._on_append is not None:
            try:
                self._on_append(written)
            except Exception:  # noqa: BLE001, S110 - the subscriber must never affect the writer
                pass
        return written


def read_events(path: str | os.PathLike[str]) -> Iterator[Event]:
    """Yield events from a JSONL log file in file order (which is ``seq`` order for a valid sealed log).

    An older log's event has its kind's current name, and the ``fp`` of its line as stored.
    """
    p = Path(path)
    with p.open("r", encoding="utf-8") as fh:
        for raw in fh:
            line = raw.strip()
            if not line:
                continue
            yield _LOGGED_EVENT.validate_json(line, strict=True)


def logical_key(record: Mapping[str, JsonValue]) -> bytes:
    """An event's identity across the two logs: every field but ``seq`` and ``fp``, canonicalized.

    ``record`` is a raw logged line or a typed event's ``content()``; a caller keys both logs the same way.
    """
    return canonicalize({name: value for name, value in record.items() if name not in ("seq", "fp")})


def key_events(events: Iterable[Event]) -> Iterator[tuple[int, bytes]]:
    """Each event's seq and ``logical_key``."""
    return ((event.seq, logical_key(event.content())) for event in events)


def pair_twins(sealed: Iterable[tuple[int, bytes]], mirror: Iterable[tuple[int, bytes]]) -> dict[int, int]:
    """Each mirror seq with the first unpaired sealed seq of the same ``logical_key``."""
    waiting: dict[bytes, deque[int]] = defaultdict(deque)
    for seq, key in sealed:
        waiting[key].append(seq)
    pairs: dict[int, int] = {}
    for seq, key in mirror:
        if waiting[key]:
            pairs[seq] = waiting[key].popleft()
    return pairs


def map_mirror_to_sealed(directory: Path) -> dict[int, int]:
    """Each mirror event's sealed twin in ``directory``: the two logs number on their own."""
    return pair_twins(
        key_events(read_events(directory / SEALED_LOG)),
        key_events(read_events(directory / MIRROR_LOG)),
    )
