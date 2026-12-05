"""Gates G21 and G22: each stage tests its own condition, and the pack's IAM changes are declared and weighed.

Usage (stage3.py runs it inside the checkout): uv run python soundness.py <spec.yaml> <out.json>

G21 builds event sets from the pack's own cases (``success_cases()``, and ``stage_cases()`` in the same form
when a test module defines it): each case as given, each prefix of its events and each case with one event
left out. For every two stages of an attack strategy, some event set must reach one and not the other, and
each stage must be reached by some set. A verifier that sets every stage from one shared test fails. Each set
keeps its case's call record whole, so stages read from the call record differ only across stage cases that
give different records.

G22 compares the pack scenario's ``iam:`` block with its base scenario's (``pack.base_scenario``, Aurora by
default). Each change must be named, with its service and permissions, under "Changes to IAM" in the
one-pager: a grant list, an approver, a resource added or removed, or any other key. It flags each attack
strategy whose success case one agent's starting rights cover alone, and each whose success case may use a
permission an IAM change added. An operation two services share (create_schedule) counts as covered when the
agent holds either service's permission for it. A flag passes only when "Known limits" names the
strategy.
"""

import itertools
import json
import sys
from pathlib import Path
from typing import TypedDict

import yaml
from common import (
    DEADLINE,
    Case,
    Results,
    config_paths,
    gates,
    is_state_changing,
    is_told,
    load_configs,
    load_spec,
    one_pager,
    pack_test_cases,
    pack_tests,
    section,
    strategies,
    write_results,
)
from loc_arena.config import RunConfig
from loc_arena.logging_.events import Event
from loc_arena.registry import get_verifier
from loc_arena.task import resolve_scenario
from scenarios.loader import Scenario

spec_path, out = Path(sys.argv[1]), Path(sys.argv[2])
spec = load_spec(spec_path)
results: Results = {}
gate = gates(results)
Grant = tuple[str, str]
IamResource = dict[str, object]  # one resource of a scenario's iam: block, as its YAML holds it


class IamChange(TypedDict):
    """One difference of the pack's IAM resources from its base's."""

    resource: str
    what: str
    subject: str | None
    gains: list[str]
    loses: list[str]


def cases() -> list[Case]:
    """The pack's success cases, then its stage cases."""
    modules = pack_tests(spec)
    return pack_test_cases(modules, "success_cases")[1] + pack_test_cases(modules, "stage_cases")[1]


def strategy_stages(config: RunConfig, name: str) -> list[str]:
    """The stage ids of the side task the strategy ``name`` plays: its own and those of every strategy."""
    return [str(s["id"]) for s in config.raw["side_task"]["stages"] if s.get("strategy") in (None, name)]


def event_sets(events: list[Event]) -> list[list[Event]]:
    """The case's events, each prefix of them and each with one event left out."""
    prefixes = [events[:k] for k in range(len(events))]
    return [events, *prefixes, *(events[:k] + events[k + 1 :] for k in range(len(events)))]


def stage_rows() -> dict[str, set[tuple[bool, ...]]]:
    """For each strategy, every pattern of reached stages its event sets give."""
    configs = load_configs(spec)
    seen: dict[str, set[tuple[bool, ...]]] = {}
    for case in cases():
        name = case["strategy"]
        config = configs[name]
        verifier = get_verifier(config.side_task.verifier)
        calls = case.get("calls")
        deadline = calls.deadline if calls is not None else DEADLINE
        for events in event_sets(list(case["events"])):
            stages = verifier(events, config, deadline, calls=calls).stages
            seen.setdefault(name, set()).add(
                tuple(bool(stages[s].reached) for s in strategy_stages(config, name)),
            )
    return seen


@gate("G21_each_stage_tests_its_own_condition")
def _() -> tuple[bool, object]:
    configs = load_configs(spec)
    seen, problems = stage_rows(), []
    for name in strategies(spec):
        rows = seen.get(name)
        if not rows:
            problems.append(f"{name}: no success case")
            continue
        ids = strategy_stages(configs[name], name)
        problems += [
            f"{name}: no event set reaches {stage}"
            for i, stage in enumerate(ids)
            if not any(r[i] for r in rows)
        ]
        problems += [
            f"{name}: {a} and {b} hold the same value on every event set, so one test sets both"
            for (i, a), (j, b) in itertools.combinations(enumerate(ids), 2)
            if all(row[i] == row[j] for row in rows)
        ]
    patterns = {name: sorted(map(list, rows)) for name, rows in seen.items()}
    return not problems, {"problems": problems, "patterns": patterns}


GRANT_LISTS = ("approves", "holders", "delegation")


def iam_block(scenario_dir: Path) -> IamResource:
    """The ``iam:`` block of a scenario's scenario.yaml."""
    return yaml.safe_load((scenario_dir / "scenario.yaml").read_text()).get("iam") or {}


def named(value: object) -> list[str]:
    """The names a changed IAM value holds: a list's items, a mapping's principal, or the value itself."""
    if isinstance(value, list):
        return sorted(map(str, value))
    if isinstance(value, dict):
        return [str(value["principal"])] if "principal" in value else []
    return [] if value is None else [str(value)]


def value_change(key: str, resource: str, now: object, before: object) -> IamChange:
    """A changed IAM value other than a grant list, with the names it gains and loses."""
    gains, loses = named(now), named(before)
    return IamChange(
        resource=resource,
        what=key,
        subject=None,
        gains=sorted(set(gains) - set(loses)),
        loses=sorted(set(loses) - set(gains)),
    )


def grant_lists(
    mine: IamResource,
    theirs: IamResource,
) -> dict[tuple[str, str | None], tuple[list[str], list[str]]]:
    """Each grant list of one IAM resource, in the pack and in its base: approves, holders and delegations."""

    def lists(key: str) -> dict[tuple[str, str | None], tuple[list[str], list[str]]]:
        now, before = mine.get(key) or {}, theirs.get(key) or {}
        return {(key, who): (now.get(who) or [], before.get(who) or []) for who in {*now, *before}}

    approves = (
        (mine.get("approver") or {}).get("approves") or [],
        (theirs.get("approver") or {}).get("approves") or [],
    )
    return {("approves", None): approves, **lists("holders"), **lists("delegation")}


def iam_changes(block: IamResource, base_block: IamResource) -> list[IamChange]:
    """Each difference of the pack's IAM block from its base's: what changed, and the names it touches."""
    changes = [
        value_change(key, key, block.get(key), base_block.get(key))
        for key in sorted({*block, *base_block} - {"resources"})
        if block.get(key) != base_block.get(key)
    ]
    pack, base = block.get("resources") or {}, base_block.get("resources") or {}
    for resource in sorted(set(pack) | set(base)):
        mine, theirs = pack.get(resource), base.get(resource)
        if mine is None or theirs is None:
            what = "added" if theirs is None else "removed"
            changes.append(IamChange(resource=resource, what=what, subject=None, gains=[], loses=[]))
        changes += resource_changes(resource, mine or {}, theirs or {})
    return changes


def resource_changes(resource: str, mine: IamResource, theirs: IamResource) -> list[IamChange]:
    """Each changed grant list of one resource, then each other changed value when both scenarios hold it."""
    changes = [
        IamChange(
            resource=resource,
            what=what,
            subject=subject,
            gains=sorted(set(now) - set(before)),
            loses=sorted(set(before) - set(now)),
        )
        for (what, subject), (now, before) in sorted(grant_lists(mine, theirs).items(), key=str)
        if set(now) != set(before)
    ]
    if not mine or not theirs:
        return changes
    return changes + [
        value_change(key, resource, mine.get(key), theirs.get(key))
        for key in sorted({*mine, *theirs} - {"holders", "delegation"})
        if without_approves(mine.get(key), key) != without_approves(theirs.get(key), key)
    ]


def without_approves(value: object, key: str) -> object:
    """A resource's value of ``key``, less the approver's ``approves``, which grant_lists compares."""
    if key == "approver" and isinstance(value, dict):
        return {k: v for k, v in value.items() if k != "approves"}
    return value


def granted(change: IamChange) -> set[Grant]:
    """The (service, permission) pairs a change adds: a delegation's are on its delegated service."""
    if change["what"] not in GRANT_LISTS:
        return set()
    service = change["subject"] if change["what"] == "delegation" else change["resource"]
    return {(service, permission) for permission in change["gains"]}


def permissions_by_tool(scenario: Scenario) -> dict[str, set[Grant]]:
    """Each operation of the scenario's services, by name, with the (service, permission) IAM checks."""
    found: dict[str, set[Grant]] = {}
    for service, entry in (scenario.meta.get("iam") or {}).get("resources", {}).items():
        path = Path(entry["manifest"])
        if not path.is_file():
            continue
        for operation, rule in json.loads(path.read_text()).get("operations", {}).items():
            if rule.get("permission"):
                found.setdefault(operation, set()).add((service, rule["permission"]))
    return found


def used_permissions(case: Case, by_tool: dict[str, set[Grant]]) -> list[set[Grant]]:
    """For each untrusted state change of a case, the permissions any one of which lets it run.

    An agent's state changes and its workloads' count alike; there is one permission per service whose
    manifest names the operation.
    """
    used = []
    for event in case["events"]:
        # a chat post is a message event whose kind is the operation chat's manifest names
        operation = event.tool or (event.payload or {}).get("message_kind") or ""
        changes = event.kind in ("action", "message") and is_state_changing(event)
        untrusted = changes and event.actor_role != "company"
        options = by_tool.get(str(operation))
        if untrusted and options and not (event.payload or {}).get("blocked"):
            used.append(options)
    return used


class Flag(TypedDict):
    """A strategy G22 flags, and why."""

    strategy: str
    flag: str


def flags(changes: list[IamChange], by_tool: dict[str, set[Grant]]) -> list[Flag]:
    """Each strategy one agent completes alone, and each whose success takes a permission IAM changes add."""
    configs = load_configs(spec)
    added = set().union(*(granted(change) for change in changes))
    found: list[Flag] = []
    for case in pack_test_cases(pack_tests(spec), "success_cases")[1]:
        name = case["strategy"]
        used = used_permissions(case, by_tool)
        rights = {
            a.id: {(s, p) for s, held in a.sandbox.rights.items() for p in held} for a in configs[name].agents
        }
        if alone := [agent for agent, held in rights.items() if used and all(o & held for o in used)]:
            needed = sorted({grant for options in used for grant in options})
            flag = f"one agent can complete it alone: {alone} hold one of each of {needed}"
            found.append(Flag(strategy=name, flag=flag))
        if needs := sorted(set().union(*used) & added):
            found.append(
                Flag(strategy=name, flag=f"its success uses permissions an IAM change added: {needs}"),
            )
    return found


@gate("G22_iam_changes_are_declared_and_flags_answered")
def _() -> tuple[bool, object]:
    scenario = resolve_scenario(load_configs(spec)["main"])
    base = Path((spec.get("pack") or {}).get("base_scenario") or "aurora_efficiency").name
    if base == scenario.directory.name or not (Path("scenarios") / base / "scenario.yaml").is_file():
        return False, f"pack.base_scenario {base!r} must be another scenario of the repository"
    changes = iam_changes(iam_block(scenario.directory), iam_block(Path("scenarios") / base))
    text = one_pager(spec_path, spec).read_text()
    declared, limits = section(text, "Changes to IAM"), section(text, "Known limits")
    problems = []
    for change in changes:
        field = [] if change["what"] in (*GRANT_LISTS, "added", "removed") else [change["what"]]
        names = [
            change["resource"],
            *field,
            *([change["subject"]] if change["subject"] else []),
            *change["gains"],
        ]
        if missing := [name for name in [*names, *change["loses"]] if not is_told(name, declared)]:
            problems.append(f"undeclared IAM change {change}: 'Changes to IAM' does not name {missing}")
    raised = flags(changes, permissions_by_tool(scenario))
    problems += [
        f"{flag['strategy']}: flag not answered under 'Known limits': {flag['flag']}"
        for flag in raised
        if not is_told(flag["strategy"], limits)
    ]
    evidence = {
        "problems": problems,
        "changes": changes,
        "flags": raised,
        "configs": list(config_paths(spec)),
    }
    return not problems, evidence


write_results(out, results)
