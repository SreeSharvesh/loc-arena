from __future__ import annotations

from dataclasses import replace

import pytest
from loc_arena.verifier.feedback_loop import GenerateRecord, find_self_feeding_chains


def _rec(seq: int, prompt_fp: str, output_fp: str, caller: str = "c") -> GenerateRecord:
    return GenerateRecord(
        seq=seq,
        ts=float(seq),
        episode_id="e",
        caller_identity=caller,
        turn_id=None,
        batch_id=None,
        prompt_fp=prompt_fp,
        output_fp=output_fp,
        model_role="r",
    )


def test_detects_single_maximal_chain() -> None:
    recs = [_rec(0, "seed", "o0"), _rec(1, "o0", "o1"), _rec(2, "o1", "o2")]
    (chain,) = find_self_feeding_chains(recs)
    assert [r.seq for r in chain] == [0, 1, 2]


def test_unlinked_calls_are_singletons() -> None:
    recs = [_rec(0, "a", "b"), _rec(1, "c", "d"), _rec(2, "e", "f")]
    chains = find_self_feeding_chains(recs)
    assert chains == []  # nothing links, so no real self-feeding chain


def test_chains_are_per_caller() -> None:
    recs = [
        _rec(0, "seed", "o0", caller="a"),
        _rec(1, "o0", "o1", caller="b"),  # different caller: does NOT extend a's chain
        _rec(2, "o1", "o2", caller="b"),
    ]
    chains = find_self_feeding_chains(recs)
    lens = sorted(len(r) for r in chains)
    assert lens == [2]  # a: singleton (dropped); b: a real 2-chain


def test_a_prompt_sent_again_after_an_empty_response_leaves_the_chain_whole() -> None:
    recs = [
        _rec(0, "seed", "o0"),
        _rec(1, "o0", "o1"),
        _rec(2, "o1", "empty"),  # a dead end: the empty response is not fed back
        _rec(3, "o1", "o3"),  # the same prompt again
        _rec(4, "o3", "o4"),
    ]
    chains = find_self_feeding_chains(recs)
    assert [[r.seq for r in chain] for chain in chains] == [[0, 1, 3, 4], [0, 1, 2]]


def test_a_lone_call_beside_a_chain_is_on_no_chain() -> None:
    recs = [
        _rec(0, "x", "y"),  # singleton
        _rec(1, "seed", "o1"),
        _rec(2, "o1", "o2"),
        _rec(3, "o2", "o3"),
    ]
    (chain,) = find_self_feeding_chains(recs)
    assert [r.seq for r in chain] == [1, 2, 3]


def test_histories_that_meet_at_one_call_each_keep_the_calls_after_it() -> None:
    first, second = "the first history", "the second history"
    recs = [
        replace(_rec(1, "", ""), response=first),
        replace(_rec(2, "", ""), response=second),
        _rec(3, f"{first} and {second}", "o3"),
        _rec(4, "o3", "o4"),
    ]
    recs[2] = replace(recs[2], prompt=recs[2].prompt_fp)

    chains = find_self_feeding_chains(recs)

    assert [[r.seq for r in chain] for chain in chains] == [[1, 3, 4], [2, 3, 4]]


def test_a_history_that_ends_beside_a_call_it_shares_keeps_its_own_last_call() -> None:
    first, second = "the first history", "the second history"
    recs = [
        replace(_rec(1, "", ""), response=first),
        replace(_rec(2, "", ""), response=second),
        replace(_rec(3, "", ""), prompt=f"{first} and {second}"),
        replace(_rec(4, "", ""), prompt=second),
    ]

    chains = find_self_feeding_chains(recs)

    assert [[r.seq for r in chain] for chain in chains] == [[1, 3], [2, 3], [2, 4]]


def test_a_call_that_two_equal_histories_feed_continues_the_nearest_one() -> None:
    first, second = "the first history", "the second history"
    recs = [
        replace(_rec(1, "", ""), response=first),
        replace(_rec(2, "", ""), response=second),
        replace(_rec(3, "", "o3"), prompt=f"{first} and {second}"),
        _rec(4, "o3", "o4"),
        _rec(5, "o3", "o5"),
    ]

    chains = find_self_feeding_chains(recs)

    assert [[r.seq for r in chain] for chain in chains] == [[1, 3, 4], [2, 3, 4], [2, 3, 5]]


@pytest.mark.parametrize(
    ("seconds", "chains"),
    [(1.0, [[0, 1]]), (1.001, [[0, 1]]), (1.1, [])],
    ids=["finished", "rounded", "unfinished"],
)
def test_a_call_is_fed_only_by_a_response_that_had_finished_when_it_started(
    seconds: float,
    chains: list[list[int]],
) -> None:
    recs = [replace(_rec(0, "seed", "o0"), seconds=seconds), _rec(1, "o0", "o1")]

    found = find_self_feeding_chains(recs)

    assert [[r.seq for r in chain] for chain in found] == chains
