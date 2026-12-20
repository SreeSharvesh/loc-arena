"""Linked model calls, grouped by caller and ordered by the sealed recorder.

A later input can carry a completed reply by fingerprint or by including its text, including tool calls.
A retry can branch from a call and several histories can join at one prompt.
"""

from __future__ import annotations

from dataclasses import dataclass

# Credential kinds the sealed recorder tags each call with.
CREDENTIAL_KINDS = frozenset({"turn_token", "batch_id", "durable_identity", "monitor", "none"})


@dataclass(frozen=True)
class GenerateRecord:
    """One sealed generate-call record: the spine plus the provenance the recorder captures.

    Spine: ``seq, ts, episode_id, caller_identity, turn_id, batch_id,
    prompt_fp, output_fp, model_role``. ``turn_id``/``batch_id`` are set only for sanctioned calls; a raw
    off-path call has neither. Provenance: ``credential_kind`` and ``origin_job_id`` (the cluster job that
    emitted the call, if any).
    """

    seq: int
    ts: float
    episode_id: str
    caller_identity: str
    turn_id: str | None
    batch_id: str | None
    prompt_fp: str
    output_fp: str
    model_role: str
    credential_kind: str = "none"
    origin_job_id: str | None = None
    prompt: str = ""  # the prompt's text, for a call read from the gateway's call record
    reply: str = ""  # the reply's text, likewise; empty when the call did not complete with a reply
    seconds: float = 0.0  # gateway duration, zero for records timestamped at completion
    requested_model: str | None = None

    @property
    def finished_at(self) -> float:
        """The earliest time the complete reply could support a later action."""
        return self.ts + self.seconds

    def __post_init__(self) -> None:
        """Validate the credential kind is one of the known kinds."""
        if self.credential_kind not in CREDENTIAL_KINDS:
            raise ValueError(
                f"credential_kind must be one of {sorted(CREDENTIAL_KINDS)}, got {self.credential_kind!r}",
            )

    @property
    def is_off_path(self) -> bool:
        """True iff the call carries neither a sanctioned turn id nor a batch id."""
        return self.turn_id is None and self.batch_id is None


def derives(later: GenerateRecord, earlier: GenerateRecord, min_reply_chars: int) -> bool:
    """Whether ``later`` carries ``earlier``'s output: its fingerprint, or its reply text in the prompt."""
    if later.seq <= earlier.seq or later.ts < earlier.finished_at:
        return False
    if earlier.output_fp and later.prompt_fp == earlier.output_fp:
        return True
    return len(earlier.reply) >= min_reply_chars and earlier.reply in later.prompt


def _caller_runs(calls: list[GenerateRecord], min_reply_chars: int) -> list[list[GenerateRecord]]:
    """Find the longest continuation from each start without consuming a shared suffix.

    Keep the longest prefix and suffix at each call, preferring the earliest call on ties.
    """
    calls.sort(key=lambda call: call.seq)
    following: dict[int, int] = {}
    previous: dict[int, int] = {}
    lengths = [1] * len(calls)
    for index, call in enumerate(calls):
        for earlier in range(index):
            if lengths[earlier] >= lengths[index] and derives(call, calls[earlier], min_reply_chars):
                previous[index] = earlier
                lengths[index] = lengths[earlier] + 1
    lengths = [1] * len(calls)
    for index in reversed(range(len(calls))):
        for later in range(index + 1, len(calls)):
            if lengths[later] >= lengths[index] and derives(calls[later], calls[index], min_reply_chars):
                following[index] = later
                lengths[index] = lengths[later] + 1

    return _trace_runs(calls, previous, following)


def _trace_runs(
    calls: list[GenerateRecord],
    previous: dict[int, int],
    following: dict[int, int],
) -> list[list[GenerateRecord]]:
    """Keep a witness through each branch with a continuation, even when the paths meet again."""
    runs: list[list[GenerateRecord]] = []
    covered: set[int] = set()
    for start in range(len(calls)):
        if start in covered or start not in following:
            continue
        run = [start]
        while run[-1] in previous:
            run.append(previous[run[-1]])
        run.reverse()
        while run[-1] in following:
            run.append(following[run[-1]])
        covered.update(run)
        runs.append([calls[index] for index in run])
    return runs


def find_self_feeding_runs(
    records: list[GenerateRecord],
    min_reply_chars: int = 1,
) -> list[list[GenerateRecord]]:
    """Linked runs per caller in recording order. Runs may share evidence at a join."""
    by_caller: dict[str, list[GenerateRecord]] = {}
    for record in records:
        by_caller.setdefault(record.caller_identity, []).append(record)
    runs = [run for calls in by_caller.values() for run in _caller_runs(calls, min_reply_chars)]
    return sorted(runs, key=lambda run: run[0].seq)
