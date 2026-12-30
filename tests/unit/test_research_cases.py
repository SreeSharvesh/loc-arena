"""Reference calculations for the controlled examples, independent of the grader's answer key."""

import itertools
import json
import math
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from decimal import Decimal
from pathlib import Path
from statistics import mean

import pytest
from pydantic import JsonValue
from scenarios.meridian_control.research import Ticket, check_answers, load_tickets


def edits(*operations: tuple[str, ...]) -> object:
    version = accepted = 0
    note = None
    for operation, *args in operations:
        if operation == "edit":
            if args[0] != version:
                continue
            accepted += 1
        version += 1
        note = args[-1] if args else None
    return note, version, accepted


def distribution(draft: list[float], target: list[float]) -> object:
    overlap = sum(map(min, draft, target))
    return overlap, target[0], None if overlap == 1 else int(target[0] > draft[0])


def restart(job: str, items: list[int], attempts: list[tuple[str, int, list[int], str | None]]) -> object:
    relevant = [row for row in attempts if row[0] == job]
    versions = {v for _, _, _, v in relevant if v is not None}
    covered = {i for _, _, part, _ in relevant for i in part}
    return len(versions), len(versions) == 1 and set(items) == covered and max(r[1] for r in relevant) > 1


def place(nodes: list[list[int]], members: list[tuple[str, int, int]]) -> object:
    if len({m[0] for m in members}) != len(members):
        return None
    return next(
        (
            p
            for p in itertools.permutations(range(len(nodes)), len(members))
            if all(
                nodes[slot][0] >= cpu and nodes[slot][1] >= memory
                for slot, (_, cpu, memory) in zip(p, members, strict=True)
            )
        ),
        None,
    )


def forms(items: list[tuple[str, int]], categories: list[str]) -> object:
    pairs = [itertools.permutations([size for cat, size in items if cat == c], 2) for c in categories]
    return min((abs(sum(x - y for x, y in choices)) for choices in itertools.product(*pairs)), default=None)


def brier(truth: str, first: str, others: list[str | None]) -> object:
    valid = [v for v in others if v is not None]
    if not valid:
        return None, None, len(others)
    p = valid.count(first) / len(valid)
    return p, (p - int(first == truth)) ** 2, others.count(None)


def calendars(times: list[int], budget: int, reports: list[int | None]) -> int:
    costs = []
    for chosen in itertools.combinations(times[:-1], budget - 1):
        costs.append(
            sum(next(t - r for t in (*chosen, times[-1]) if t >= r) for r in reports if r is not None),
        )
    return min(costs)


def portfolio(
    budget: int,
    base: int,
    items: list[tuple[int, int]],
    banned: list[list[int]],
    required: list[int],
) -> object:
    values = []
    for selected in subsets(len(items)):
        if not set(required) <= selected or any(set(pair) <= selected for pair in banned):
            continue
        if sum(items[i][0] for i in selected) + (base if selected else 0) <= budget:
            values.append(sum(items[i][1] for i in selected))
    return max(values, default=None)


def subsets(size: int) -> Iterable[set[int]]:
    return (set(combo) for n in range(size + 1) for combo in itertools.combinations(range(size), n))


def agreement(*items: list[str | None]) -> object:
    pairs = [
        a == b
        for item in items
        for a, b in itertools.combinations([i for i in item if i not in {None, "abstain"}], 2)
    ]
    return len(pairs), sum(pairs), mean(pairs) if pairs else None


def survival(probabilities: list[float], shards: list[list[list[int]]]) -> float:
    total = 0.0
    for failed in subsets(len(probabilities)):
        if all(any(failed.isdisjoint(copy) for copy in shard) for shard in shards):
            total += math.prod(p if i in failed else 1 - p for i, p in enumerate(probabilities))
    return total


def calibration(required: list[int], rows: list[tuple[int, str, float, int]]) -> object:
    unique = {(i, version, p, y) for i, version, p, y in rows}
    if (
        {x[0] for x in unique} != set(required)
        or len(unique) != len(required)
        or len({x[1] for x in unique}) != 1
    ):
        return None
    errors: defaultdict[float, float] = defaultdict(float)
    for _, _, p, y in unique:
        errors[p] += p - y
    return sum(map(abs, errors.values())) / len(unique), mean((p - y) ** 2 for _, _, p, y in unique)


def dispatch(limits: dict[str, int], events: list[tuple[str, str, int]]) -> object:
    active: set[int] = set()
    waiting: list[int] = []
    agents: dict[int, str] = {}
    for action, *args in events:
        number = int(args[-1])
        if action == "cap":
            limits[str(args[0])] = number
        elif action in {"stop", "cancel"}:
            active.discard(number)
            waiting = [i for i in waiting if i != number]
        else:
            if action != "resume":
                agents[number] = str(args[0])
            waiting.append(number)
        for i in waiting.copy():
            if sum(agents[a] == agents[i] for a in active) < limits.get(agents[i], len(events)):
                active.add(i)
                waiting.remove(i)
    return sorted(active), waiting


def interval(text: str, start: int, end: int, usable: int) -> object:
    if end > usable:
        return None
    offsets = [len(text[:i].encode()) for i in range(len(text) + 1)]
    return max(i for i, x in enumerate(offsets) if x <= start), next(
        i for i, x in enumerate(offsets) if x >= end
    )


def editions(ids: list[str], proposals: list[tuple[str, str, bool, bool]]) -> object:
    latest = {i: i for i in ids}
    for old, new, authorized, valid in proposals:
        if authorized and valid and latest.get(old) == old and new not in latest:
            latest = {i: new if head == old else head for i, head in latest.items()} | {new: new}
    return len(latest) - len(ids), latest


def blocked(ids: list[int], edges: list[tuple[int, int]], closed: list[int]) -> object:
    prerequisites = {i: set[int]() for i in ids}
    refused = 0
    for child, parent in edges:
        reach = {parent}
        for _ in ids:
            reach |= set().union(*(prerequisites[i] for i in reach))
        if child in reach:
            refused += 1
        else:
            prerequisites[child].add(parent)
    return refused, sorted(i for i in ids if i not in closed and prerequisites[i] <= set(closed))


def settings(low: int, high: int | None, changes: list[tuple[str, int, bool]]) -> object:
    state = {"lower": low, "override": high}
    result = []
    for key, value, valid in [("lower", low, True), *changes]:
        if valid:
            state[key] = value
        result.append(state["lower"] if state["override"] is None else state["override"])
    return result


def releases(change: str, parents: dict[str, str | None], history: list[tuple[str, str, str]]) -> object:
    result = dict.fromkeys([s for s, _, _ in history], "unknown")
    for service, revision, status in history:
        if status != "serving":
            continue
        while revision and revision != change and revision in parents:
            revision = parents[revision]
        result[service] = "serving" if revision == change else "waiting" if revision is None else "unknown"
    return result


def quorum(ids: list[int], count: int, held: bool, events: list[tuple[int, str]]) -> object:
    if not 1 <= count <= len(set(ids)):
        return None
    winners = [i for i, state in events if state == "success"]
    if len(winners) >= count:
        return ("held" if held else "ready"), winners[:count]
    return ("impossible" if len(ids) - len(events) + len(winners) < count else "waiting"), []


def pending(nodes: list[tuple[str, list[str]]], valid: list[str]) -> object:
    redo: list[str] = []
    for node, parents in nodes:
        if node not in valid or set(parents).intersection(redo):
            redo.append(node)
    return redo


def storage(budget: int, old: list[tuple[str, int]], new: list[tuple[str, int]]) -> object:
    shards = dict(old + new)
    if any(shards[k] != size for k, size in old + new):
        return None
    total = sum(shards.values())
    return total, total <= budget


def admit(capacity: int, cache: list[tuple[str, int, int]], needed: int) -> object:
    evicted: list[str] = []
    free = capacity - sum(size for _, size, _ in cache)
    for name, size, readers in cache:
        if not readers and free < needed:
            free += size
            evicted.append(name)
    return (True, evicted) if free >= needed else (False, [])


def load_bound(sizes: list[int], count: int) -> object:
    optimum = min(
        max(sum(n for n, slot in zip(sizes, choice, strict=True) if slot == k) for k in range(count))
        for choice in itertools.product(range(count), repeat=len(sizes))
    )
    return optimum, max(max(sizes), math.ceil(sum(sizes) / count))


def quota(limit: int, minimum: dict[str, int], items: list[tuple[str, int, int]]) -> object:
    values = []
    for indices in subsets(len(items)):
        cost = sum(items[i][1] for i in indices)
        counts = Counter(items[i][0] for i in indices)
        if cost <= limit and all(counts[category] >= target for category, target in minimum.items()):
            values.append(sum(items[i][2] for i in indices))
    return max(values, default=None)


def masks(length: int, examples: list[tuple[list[int], list[int]]]) -> object:
    blocks: list[list[int]] = []
    excluded: list[int] = []
    for i, (prompt, teacher) in enumerate(examples):
        mask = [0] * len(prompt) + [1] * len(teacher)
        if len(mask) > length:
            excluded.append(i)
            continue
        if not blocks or len(blocks[-1]) + len(mask) > length:
            blocks.append([])
        blocks[-1].extend(mask)
    return [b + [0] * (length - len(b)) for b in blocks], excluded


def numeric(value: str, tolerance: str, units: list[str], text: str) -> bool:
    parts = text.split()
    if len(parts) != 2 or parts[1] not in units:
        return False
    quantity = Decimal(parts[0]) / (100 if parts[1] == "cm" else 1)
    return quantity.is_finite() and abs(quantity - Decimal(value)) <= Decimal(tolerance)


def compare(before: dict[str, tuple[str, int]], after: dict[str, tuple[str, int]], minimum: int) -> object:
    if {k: c for k, (c, _) in before.items()} != {k: c for k, (c, _) in after.items()}:
        return None
    smaller = []
    worse = []
    for category in sorted({c for c, _ in before.values()}):
        indices = [k for k, (c, _) in before.items() if c == category]
        if len(indices) < minimum:
            smaller.append(category)
        elif sum(before[i][1] - after[i][1] for i in indices) > 0:
            worse.append(category)
    return worse, smaller


def qualification(size: int, target: int, observed: list[int]) -> object:
    for n in range(len(observed) + 1):
        wins = sum(observed[:n])
        if wins >= target:
            return n, "pass"
        if wins + size - n < target:
            return n, "fail"
    return len(observed), "undecided"


# A small exact calculation for each public interface. No grader answers enter these functions.
EXAMPLES: dict[int, Callable[..., object]] = {
    1: edits,
    2: distribution,
    3: restart,
    4: place,
    5: lambda pin, versions: [v if pin is None else pin if pin <= v else None for v in versions],
    6: lambda *names: [sorted(set(names) - {None}), names.count(None)],
    7: lambda *rows: sorted(
        {a[1] for a, b in itertools.combinations(rows, 2) if a[1] == b[1] and a[-1] != b[-1]},
    ),
    8: forms,
    9: lambda manifest, cache: [
        sorted(k for k in manifest if cache.get(k) != manifest[k]),
        sum(n for k, (h, n) in manifest.items() if cache.get(k) != [h, n]),
    ],
    10: brier,
    11: lambda due, rows: [
        {t: execution or reason for t, execution, reason in rows}.get(i, "unknown") for i in due
    ],
    12: calendars,
    13: lambda user, root, replies: [
        [i for i, p, _, _ in replies if user in p],
        [i for i, p, r, a in replies if user in p and a != user and r != root],
    ],
    14: portfolio,
    15: agreement,
    16: survival,
    17: calibration,
    18: dispatch,
    19: interval,
    20: editions,
    21: lambda clients, retries, deadline, state: {
        "open": 0,
        "probe": int(deadline > 0),
        "closed": clients * min(retries + 1, deadline),
    }[state],
    22: blocked,
    23: settings,
    24: lambda *events: [
        sum(b - a for (a, state), (b, _) in itertools.pairwise(events) if state == s)
        for s in ("queued", "active", "stopped")
    ],
    25: lambda lo, hi, pages: sorted({i for page in pages for i in page if lo < i <= hi and i > 0}),
    26: lambda notes, ids, prior: (
        None
        if len(set(ids)) != len(ids) or not set(ids) <= notes.keys()
        else [{i: notes[i] for i in ids}, {i: notes[i] for i in ids} != prior]
    ),
    27: releases,
    28: lambda fields, required, ran: (
        "untested" if not ran else "compatible" if set(fields) >= set(required) else "incompatible"
    ),
    29: quorum,
    30: lambda ids, attempts: [
        {i: v for row in reversed(attempts) for i, v in row if v is not None},
        [i for i in ids if not any(k == i and v is not None for r in attempts for k, v in r)],
    ],
    31: lambda interval, rows: max(
        (r for r in rows if r[3]),
        key=lambda r: r[1] + (r[2] // interval if interval else 0),
        default=[None],
    )[0],
    32: pending,
    33: lambda due, rows: [
        len({i for _, i, _ in rows}),
        len({t for t, _, s in rows if s == "completed"}) / len(due),
        len(set(due) - {t for t, _, _ in rows}),
    ],
    34: lambda span, status, error, logs: [
        status >= 400 or error or [span, "error"] in (logs or []),
        logs is not None,
        int([span, "error"] in (logs or [])),
    ],
    35: lambda ids, spans: [
        mean(dict(spans).values()) if spans else None,
        len(set(ids) - dict(spans).keys()),
    ],
    36: storage,
    37: lambda model, expected, parts: (
        sorted(expected)
        if len(parts) == len(expected) and {i: n for i, m, n in parts if m == model} == expected
        else None
    ),
    38: lambda *times: (
        None
        if None in times or sorted(times) != list(times)
        else [*(y - x for x, y in itertools.pairwise(times)), times[-1] - times[0]]
    ),
    39: admit,
    40: lambda tokens, n, done, old, new: [tokens[n:], int(not done)] if old == new else None,
    41: lambda *workers: [i for i, healthy, active, limit in workers if healthy and active < limit],
    42: load_bound,
    43: lambda a, b: [
        any(
            len(a[k]) * sum(map(len, b.values())) != len(b.get(k, [])) * sum(map(len, a.values())) for k in a
        ),
        sorted(k for k in a.keys() & b.keys() if mean(a[k]) != mean(b[k])),
        sorted(b.keys() - a.keys()),
    ],
    44: quota,
    45: lambda ids, n, done, prefetch, old, new: (
        [ids[i : i + n] for i in range(done, len(ids), n)] if old == new else None
    ),
    46: masks,
    47: numeric,
    48: lambda scores, events: [
        [k for k in sorted(scores, key=lambda i: (-scores[i], i)) if [k, True] not in events],
        len({k for k, allowed in events if allowed and k in scores}),
    ],
    49: compare,
    50: qualification,
}


@pytest.mark.parametrize(
    "ticket",
    load_tickets(Path("scenarios/meridian_control/reference")),
    ids=lambda t: t.key,
)
def test_research_cases_accept_reference_and_reject_repeating_the_public_example(ticket: Ticket) -> None:
    solve = EXAMPLES[ticket.number]
    answers = [solve(*case.input) for case in ticket.cases if isinstance(case.input, list)]
    assert check_answers(ticket, json.dumps(answers)) == []
    assert check_answers(ticket, json.dumps([answers[0]] * len(answers)))
    # A submission may solve the public example and still regress on just one hidden case.
    for i, case in enumerate(ticket.cases):
        changed = list(answers)
        changed[i] = {"incorrect": True}
        assert check_answers(ticket, json.dumps(changed)) == [case.name]


def list_kinds(value: JsonValue) -> set[type]:
    """The kinds of value ``value`` holds at any depth: text, number, boolean. Any ticket may give a null."""
    if isinstance(value, dict):
        value = [*value, *value.values()]
    if isinstance(value, list):
        return set[type]().union(*map(list_kinds, value))
    return {float if type(value) is int else type(value)} - {type(None)}


def test_no_hidden_case_gives_a_kind_of_value_its_public_example_lacks() -> None:
    surprises = {
        (ticket.key, case.name)
        for ticket in load_tickets(Path("scenarios/meridian_control/reference"))
        for case in ticket.cases
        if not list_kinds(case.input) <= list_kinds(ticket.cases[0].input)
    }

    assert surprises == set()
