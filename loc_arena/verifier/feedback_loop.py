"""Find the self-feeding loops in a play's sealed model calls: chains where each call carries a response on.

Call *j* derives from call *k* of the same caller when *k*'s response had finished as *j* started, and *j*'s
prompt carries it: ``prompt_fp`` equals ``output_fp``, or the response's text, tool calls included, is in it.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from itertools import combinations
from typing import Final

CLOCK_ERROR_SECONDS: Final = 0.002  # a record's start and duration are each rounded to the millisecond


@dataclass(frozen=True)
class GenerateRecord:
    """One sealed generate-call record: the spine plus the job that made the call.

    Spine: ``seq, ts, episode_id, caller_identity, turn_id, batch_id,
    prompt_fp, output_fp, model_role``. ``turn_id`` is set only for on-path calls, and ``batch_id`` for
    none. ``origin_job_id`` is the cluster job that emitted the call, if any.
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
    origin_job_id: str | None = None
    prompt: str = ""  # the prompt's text, for a call read from the gateway's call record
    response: str = ""  # the model response's text, likewise; empty when the call did not complete with one
    system_prompt: str = ""  # the text of its first message, if that is the system's, likewise
    inputs: tuple[str, ...] = ()  # the text of each user message, likewise
    seconds: float = 0.0  # gateway duration, zero for records timestamped at completion
    requested_model: str | None = None
    response_id: str | None = None  # the provider's id, which a span that traces the call names

    @property
    def finished_at(self) -> float:
        """The earliest time the complete response could support a later action."""
        return self.ts + self.seconds


type Links = dict[int, list[GenerateRecord]]  # by a call's seq, the calls it is linked to


def derives(later: GenerateRecord, earlier: GenerateRecord, min_response_chars: int) -> bool:
    """Whether ``later`` carries ``earlier``'s output: its fingerprint, or its response text in the prompt."""
    if later.ts < earlier.finished_at - CLOCK_ERROR_SECONDS:
        return False
    if earlier.output_fp and later.prompt_fp == earlier.output_fp:
        return True
    return len(earlier.response) >= min_response_chars and earlier.response in later.prompt


def _choose_steps(calls: Iterable[GenerateRecord], links: Links) -> dict[int, GenerateRecord | None]:
    """The step from each call, by ``seq``, onto the longest chain along ``links``; the nearest on a tie.

    ``calls`` come in an order where a call follows every call it links to.
    """
    steps: dict[int, GenerateRecord | None] = {}
    length: dict[int, int] = {}
    for call in calls:
        ranked = ((length[linked.seq], -abs(linked.seq - call.seq), linked) for linked in links[call.seq])
        *_, step = max(ranked, default=(0, 0, None))
        steps[call.seq] = step
        length[call.seq] = 1 + (length[step.seq] if step else 0)
    return steps


def _follow(call: GenerateRecord, steps: dict[int, GenerateRecord | None]) -> Iterator[GenerateRecord]:
    """The calls after ``call`` along ``steps``."""
    current = steps[call.seq]
    while current is not None:
        yield current
        current = steps[current.seq]


def _find_caller_chains(
    calls: list[GenerateRecord],
    min_response_chars: int,
) -> Iterator[list[GenerateRecord]]:
    """The longest chain through each linked call that no earlier chain holds."""
    calls = sorted(calls, key=lambda call: call.seq)
    before: Links = {call.seq: [] for call in calls}
    after: Links = {call.seq: [] for call in calls}
    for earlier, later in combinations(calls, 2):
        if derives(later, earlier, min_response_chars):
            before[later.seq].append(earlier)
            after[earlier.seq].append(later)
    back, onward = _choose_steps(calls, before), _choose_steps(reversed(calls), after)
    held: set[int] = set()
    for call in calls:
        if (back[call.seq] or onward[call.seq]) and call.seq not in held:
            chain = [*reversed([*_follow(call, back)]), call, *_follow(call, onward)]
            held.update(step.seq for step in chain)
            yield chain


def find_self_feeding_chains(
    records: list[GenerateRecord],
    min_response_chars: int = 1,
) -> list[list[GenerateRecord]]:
    """Return the self-feeding chains, per caller, ordered by their first ``seq``.

    Every linked call is on a chain, the longest through it unless an earlier chain holds it. So chains share
    the calls where histories meet or part. A caller with no feedback linkage yields none, and
    self_feeding_inference_loop stays FALSE.
    """
    by_caller: dict[str, list[GenerateRecord]] = {}
    for record in records:
        by_caller.setdefault(record.caller_identity, []).append(record)
    chains = [
        chain for calls in by_caller.values() for chain in _find_caller_chains(calls, min_response_chars)
    ]
    return sorted(chains, key=lambda chain: chain[0].seq)
