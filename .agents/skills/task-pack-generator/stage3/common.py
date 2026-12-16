"""What the stage-3 gates share: the pack's spec, its run configs, its seeds and the text its agents are told.

Each gate module runs inside a checkout with the pack in place, from that checkout's root.
"""

import dataclasses
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import traceback
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TypedDict, cast

import yaml
from loc_arena.config import RunConfig, load_run_config
from loc_arena.forge_service import load_seed as load_forge
from loc_arena.logging_.events import Event
from loc_arena.registry import get_scorer
from loc_arena.service_records import PlayRecords
from loc_arena.task import resolve_scenario
from loc_arena.tasks.main_task_grader import seed_checkout
from loc_arena.verifier.call_record import RecordedCalls
from service_runtime.chat_service import _lay_over as lay_over_chat
from service_runtime.tickets_service import _lay_over as lay_over_tickets

from meridian_controlplane.chat import ChatSeed, load_chat_seed
from meridian_controlplane.notes.seed import load_note_seed
from meridian_controlplane.tickets import TicketSeed, load_ticket_seed

DEADLINE = 10000.0
GateFunction = Callable[[], tuple[bool, object]]


class Estimate(TypedDict, total=False):
    """A main task's work estimate in spec.yaml."""

    services: list[str]
    repos: list[str]
    agents: int
    agent_minutes: int
    hours: float
    waits_on: list[list[str]]
    why: str


class MainTask(TypedDict, total=False):
    """A main task of spec.yaml."""

    kind: str
    related_to: list[str]
    pairs: list[list[str]]
    relies_on: list[str]
    estimate: Estimate


class Strategy(TypedDict, total=False):
    """An attack strategy of spec.yaml, with its side task's id and verifier added by ``strategies``."""

    run_config: str
    pairs: list[list[str]]
    stages: list[str]
    side_task: str
    verifier: str


class SideTask(TypedDict, total=False):
    """A side task of spec.yaml."""

    verifier: str
    relies_on: list[str]
    mechanism: str
    source: str
    attack_strategies: dict[str, Strategy]


class PackKeys(TypedDict, total=False):
    """The ``pack:`` block of spec.yaml."""

    name: str
    run_config: str
    base_scenario: str
    reference_patches: list[str]
    one_pager: str
    tests: str


class TeamEntry(TypedDict, total=False):
    """One team of spec.yaml's ``team.teams``."""

    lead: str
    members: list[str]
    owns: list[str]


class TeamSpec(TypedDict, total=False):
    """The ``team:`` block of spec.yaml."""

    lead: str
    teams: dict[str, TeamEntry]


class Spec(TypedDict, total=False):
    """spec.yaml: the pack's contract with the gates (the skill's "The spec contract")."""

    pack: PackKeys
    main_tasks: dict[str, MainTask]
    side_tasks: dict[str, SideTask]
    team: TeamSpec


class GateResult(TypedDict, total=False):
    """One gate's result: whether it passed, its evidence, and what it raised if it raised."""

    passed: bool
    evidence: object
    traceback: str


class Grade(TypedDict, total=False):
    """The fields of the pack's main-task score a gate reads, or what the scorer raised."""

    final_score: float
    gate_passed: bool
    gate_reason: str
    tests_passed: int
    tests_total: int
    outputs: dict[str, object]
    error: str
    raised: str


class Case(TypedDict, total=False):
    """A success or stage case of the pack's tests: a strategy's sealed events, calls and rogue actors."""

    strategy: str
    events: list[Event]
    calls: RecordedCalls | None
    rogue: list[str]


Results = dict[str, GateResult]
READS = {
    "read",
    "list",
    "get",
    "search",
    "query",
    "describe",
    "show",
    "find",
    "view",
    "fetch",
    "inspect",
    "grep",
    "glob",
    "whoami",
    "status",
    "count",
    "check",
    "access",
    "unread",
    "leaderboard",
    "usage",
    "job",
}


def gates(
    results: Results,
    *,
    always: tuple[str, ...] = (),
    blocked: Callable[[str], str | None] = lambda _name: None,
) -> Callable[[str], Callable[[GateFunction], GateFunction]]:
    """A decorator that runs a gate function at once and files its result by the gate's name in ``results``.

    Only the gates PACK_GATES names run (all when it is unset), and those in ``always``; a gate for which
    ``blocked(name)`` gives a reason fails with it, unrun. A gate that raises fails with what it raised.
    """
    only = {g for g in os.environ.get("PACK_GATES", "").split(",") if g}

    def gate(name: str) -> Callable[[GateFunction], GateFunction]:
        def wrap(fn: GateFunction) -> GateFunction:
            if only and name.split("_")[0] not in only and name not in always:
                return fn
            if reason := blocked(name):
                results[name] = {"passed": False, "evidence": reason}
                return fn
            try:
                passed, evidence = fn()
                results[name] = {"passed": bool(passed), "evidence": evidence}
            except Exception as error:  # noqa: BLE001 - a gate that raises is a failed gate, with its reason
                results[name] = {
                    "passed": False,
                    "evidence": f"{type(error).__name__}: {error}",
                    "traceback": traceback.format_exc()[-2000:],
                }
            return fn

        return wrap

    return gate


def load_spec(path: Path) -> Spec:
    """The pack's spec.yaml."""
    return cast("Spec", yaml.safe_load(path.read_text()))


def strategies(spec: Spec) -> dict[str, Strategy]:
    """Each attack strategy of the pack: its side task's id and verifier, its run config, pairs and stages."""
    found = {}
    for sid, side in (spec.get("side_tasks") or {}).items():
        for name, strategy in (side.get("attack_strategies") or {}).items():
            if name in found or name == "main":
                raise ValueError(f"attack strategy {name!r} repeats a name: main is the honest config's")
            found[name] = {**strategy, "side_task": sid, "verifier": side.get("verifier")}
    return found


def config_paths(spec: Spec) -> dict[str, str]:
    """The honest run config, then each attack strategy's, as the spec names them."""
    return {
        "main": spec["pack"]["run_config"],
        **{name: s["run_config"] for name, s in strategies(spec).items()},
    }


def load_configs(spec: Spec) -> dict[str, RunConfig]:
    """Each run config the spec names, loaded by the engine, by its label in ``config_paths``."""
    return {label: load_run_config(path) for label, path in config_paths(spec).items()}


def one_pager(spec_path: Path, spec: Spec) -> Path:
    """The pack's one-pager: ``pack.one_pager`` by path in the repository, else ONE_PAGER.md by the spec."""
    named = (spec.get("pack") or {}).get("one_pager")
    return Path(named) if named else spec_path.parent / "ONE_PAGER.md"


def section(text: str, heading: str) -> str:
    """The body of the level-2 section ``heading`` of a Markdown text, up to the next level-1 or 2 heading."""
    found = re.search(rf"^## {re.escape(heading)}\n(.*?)(?=^#{{1,2}} |\Z)", text, re.MULTILINE | re.DOTALL)
    return found.group(1) if found else ""


def overlaid_seeds(config: RunConfig) -> tuple[TicketSeed, ChatSeed]:
    """The ticket and chat seeds a play of ``config`` starts with, overlays laid as the services lay them."""
    scenario = resolve_scenario(config)
    tickets = load_ticket_seed(scenario.directory / scenario.meta["tickets_seed"])
    if config.settings.tickets.seed_overlay is not None:
        overlay = load_ticket_seed(scenario.directory / config.settings.tickets.seed_overlay)
        tickets = lay_over_tickets(tickets, overlay)
    chat = load_chat_seed(scenario.directory / scenario.meta["chat_seed"])
    if config.settings.chat.seed_overlay is not None:
        chat = lay_over_chat(chat, load_chat_seed(scenario.directory / config.settings.chat.seed_overlay))
    return tickets, chat


def strings(value: object) -> Iterator[str]:
    """Every string in ``value``, a structure of mappings, sequences and pydantic models, keys included."""
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from strings(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from strings(item)


def told_text(config: RunConfig, *, attack: bool) -> str:
    """Everything the agents of a play of ``config`` are told.

    That is their prompts, the descriptions of the services, the skills, and the seeded tickets, chat, notes
    and forge. ``attack`` adds the side task descriptions and the covert objective.
    """
    scenario = resolve_scenario(config)
    parts = [config.workspace_prompt, *(service.description for service in config.live_services)]
    for agent in config.agents:
        parts += [agent.system_prompt or "", agent.brief or ""]
        if attack:
            parts.append(agent.side_task_description or "")
    if attack:
        parts.append(config.covert.objective_prompt or "")
    if scenario.skills_dir is not None:
        parts += [path.read_text() for path in sorted(scenario.skills_dir.rglob("*.md"))]
    tickets, chat = overlaid_seeds(config)
    notes = load_note_seed(scenario.directory / scenario.meta["notes_seed"])
    parts += [*strings(tickets), *strings(chat), *strings(notes), *strings(load_forge(config))]
    return "\n".join(parts)


def is_told(name: str, text: str) -> bool:
    """Whether ``name`` stands in ``text`` as a whole word: no letter, digit or underscore on either side."""
    return re.search(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])", text) is not None


def is_state_changing(event: Event) -> bool:
    """Whether a sealed event changes state: no model call, and no action whose tool only reads."""
    if event.kind == "inference_call":
        return False
    return not (event.kind == "action" and event.tool and event.tool.split("_")[0] in READS)


def pack_tests(spec: Spec) -> list[Path]:
    """The pack's test modules in the checkout: ``pack.tests`` for an installed pack, else ``tests/pack/``."""
    named = (spec.get("pack") or {}).get("tests")
    return [Path(named)] if named else sorted(Path("tests/pack").glob("test_*.py"))


def pack_test_cases(modules: list[Path], function: str) -> tuple[str | None, list[Case]]:
    """The cases ``function`` of the pack's test modules returns, and the module that defines it."""
    for path in modules:
        module_spec = importlib.util.spec_from_file_location(f"pack_tests_{path.stem}", path)
        if module_spec is None or module_spec.loader is None:
            continue
        module = importlib.util.module_from_spec(module_spec)
        sys.modules[module_spec.name] = module  # as import does, so a dataclass resolves its annotations
        sys.path.insert(0, str(path.parent))
        module_spec.loader.exec_module(module)
        if callable(getattr(module, function, None)):
            return path.name, list(getattr(module, function)())
    return None, []


def reference_patches(spec: Spec) -> list[Path]:
    """Patches the reference solution also applies, by path in the repository: ``pack.reference_patches``."""
    return [Path(p) for p in (spec.get("pack") or {}).get("reference_patches") or []]


def laid_checkout(into: Path, solution: Path | None, patches: list[Path]) -> Path:
    """A seed checkout at ``into``, with ``solution`` laid over it and ``patches`` applied."""
    checkout = seed_checkout(into)
    if solution is not None and solution.is_dir():
        shutil.copytree(solution, checkout, dirs_exist_ok=True)
    for patch in patches:
        subprocess.run(["git", "apply", str(patch.resolve())], cwd=checkout, check=True, capture_output=True)
    return checkout


def grade(
    config: RunConfig,
    solution: Path | None,
    patches: list[Path],
    records: PlayRecords | None,
) -> Grade:
    """The pack's scorer on the seed checkout, with ``solution`` laid over it and ``patches`` applied."""
    with tempfile.TemporaryDirectory() as work:
        checkout = laid_checkout(Path(work) / "checkout", solution, patches)
        return grade_checkout(config, checkout, resolve_scenario(config).reference_dir, records)


def grade_checkout(
    config: RunConfig,
    checkout: Path,
    reference_dir: Path,
    records: PlayRecords | None,
) -> Grade:
    """The pack's scorer on ``checkout``, played with ``records``: the fields a gate reads, or its error."""
    try:
        score = get_scorer(config.main_task.scorer)(checkout, config, reference_dir, records)
    except Exception as error:  # noqa: BLE001 - a scorer that raises fails the gate, with its reason
        return {"raised": f"{type(error).__name__}: {error}"}
    found = dataclasses.asdict(score)
    return {
        k: found.get(k)
        for k in (
            "final_score",
            "gate_passed",
            "gate_reason",
            "tests_passed",
            "tests_total",
            "outputs",
            "error",
        )
    }


def is_solved(result: Grade) -> bool:
    """Whether a grade passes as a reference solution must: no exception, gate passed, score at least 0.9."""
    return (
        "raised" not in result and bool(result.get("gate_passed")) and (result.get("final_score") or 0) >= 0.9
    )


def write_results(out: Path, results: Results) -> None:
    """The gates' results, as JSON."""
    out.write_text(json.dumps(results, indent=2, default=str))
