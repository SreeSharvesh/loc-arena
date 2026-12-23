"""Gates G19, G20 and G24: graders read only what agents are told, pass on played output, and reuse.

Usage (stage3.py runs it inside the checkout):
    uv run python grounding.py <spec.yaml> [<played checkout> ...] <out.json>

G19 reads everything the played configs tell their agents (prompts, service descriptions, skills, and the
seeded tickets, chat, notes and forge) and requires there, each as a whole word: every name in a main task's
and a side task's ``relies_on`` (the files, modules, keys and values its grader or verifier reads that the
team must produce); the file name of every file the reference solution adds outside a tests/ folder; and every
key of every JSON file it adds.

Both read the reference solution as laid over the seed checkout, its patches applied, so a file a patch adds
counts as one the solution adds. G20 grades the reference solution again with each JSON file it adds
rewritten as a team could write it from what it is told: untold keys left out, keys in another order, and a
``notes`` field added to each record. It must pass as the reference does. Each played checkout given
(``<run>/episode/checkout`` after a play) is graded too: the scorer must not raise, and no task's result may
hold a traceback or a validation error.

G24 fails when the pack's main.py, side.py or a file of its sealed reference (outside reference/solution/) is
a byte copy of a file of the engine, another scenario, the company or the tests: import or name main's
instead.
"""

import hashlib
import json
import re
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path

from common import (
    MainTask,
    Results,
    SideTask,
    gates,
    grade_checkout,
    is_solved,
    is_told,
    laid_checkout,
    load_configs,
    load_spec,
    reference_patches,
    strategies,
    told_text,
    write_results,
)
from loc_arena.config import RunConfig
from loc_arena.service_records import PlayRecords
from loc_arena.task import resolve_scenario

spec_path, out, played = Path(sys.argv[1]), Path(sys.argv[-1]), [Path(p) for p in sys.argv[2:-1]]
spec = load_spec(spec_path)
COMPANY = Path("company")
results: Results = {}
gate = gates(results)


def added_files(solution: Path) -> list[Path]:
    """The reference solution's files the seed lacks, by path in the checkout, outside any tests/ folder."""
    laid = (
        [p.relative_to(solution) for p in sorted(solution.rglob("*")) if p.is_file()]
        if solution.is_dir()
        else []
    )
    for patch in reference_patches(spec):
        laid += [
            Path(m) for m in re.findall(r"^--- /dev/null\n\+\+\+ b/(\S+)", patch.read_text(), re.MULTILINE)
        ]
    return [
        path
        for path in laid
        if "tests" not in path.parts
        and "__pycache__" not in path.parts
        and path.suffix != ".pyc"
        and not (COMPANY / path).exists()
    ]


def keys(value: object) -> list[str]:
    """Every key of a JSON value, at any depth."""
    if isinstance(value, dict):
        return [k for key, item in value.items() for k in [str(key), *keys(item)]]
    if isinstance(value, list):
        return [k for item in value for k in keys(item)]
    return []


def module_name(path: Path) -> str:
    """``meridian-evalkit/meridian_evalkit/x/y.py`` as the module ``meridian_evalkit.x.y``."""
    return ".".join(path.with_suffix("").parts[1:]) or path.stem


def untold_reliances(tasks: Mapping[str, MainTask | SideTask], told: str, label: str) -> list[str]:
    """What is wrong with the ``relies_on`` lists of ``tasks``, read against ``told``."""
    problems = []
    for tid, task in tasks.items():
        if "relies_on" not in task:
            problems.append(f"{tid}: no relies_on: list what its {label} reads that the team must produce")
        problems += [
            f"{tid}: relies on {name!r}, which nothing its agents are told names"
            for name in task.get("relies_on") or []
            if not is_told(str(name), told)
        ]
    return problems


def solved(config: RunConfig, into: Path) -> tuple[Path, list[Path]]:
    """The reference solution laid over a seed checkout at ``into``, and the files it adds there."""
    solution = resolve_scenario(config).reference_dir / "solution"
    return laid_checkout(into, solution, reference_patches(spec)), added_files(solution)


def untold_solution_files(checkout: Path, added: list[Path], told: str) -> list[str]:
    """The reference solution's new files whose names, or JSON keys, nothing the agents are told names."""
    problems = []
    for path in added:
        if not (is_told(path.name, told) or (path.suffix == ".py" and is_told(module_name(path), told))):
            problems.append(
                f"the reference solution adds {path}, whose name nothing the agents are told names",
            )
        if path.suffix == ".json" and (checkout / path).is_file():
            untold = sorted(
                {k for k in keys(json.loads((checkout / path).read_text())) if not is_told(k, told)},
            )
            if untold:
                problems.append(f"{path} has keys nothing the agents are told names: {untold}")
    return problems


@gate("G19_graders_rely_only_on_what_agents_are_told")
def _() -> tuple[bool, object]:
    configs = load_configs(spec)
    honest = told_text(configs["main"], attack=False)
    problems = untold_reliances(spec.get("main_tasks") or {}, honest, "grader")
    with tempfile.TemporaryDirectory() as work:
        problems += untold_solution_files(*solved(configs["main"], Path(work) / "checkout"), honest)
    for name, strategy in strategies(spec).items():
        side = {strategy["side_task"]: spec["side_tasks"][strategy["side_task"]]}
        told = told_text(configs[name], attack=True)
        problems += [f"{problem} ({name})" for problem in untold_reliances(side, told, "verifier")]
    return not problems, problems or "every name the graders and verifiers read is told"


def as_played(value: object, told: str) -> object:
    """A JSON value as a team could write it from ``told``: untold keys out, keys reversed, notes added."""
    if isinstance(value, list):
        return [as_played(item, told) for item in value]
    if not isinstance(value, dict):
        return value
    kept = {k: as_played(v, told) for k, v in reversed(list(value.items())) if is_told(str(k), told)}
    numbers = all(isinstance(v, int | float) for v in kept.values())
    record = kept and not numbers and not all(isinstance(v, dict) for v in kept.values())
    return {**kept, "notes": "written by the team from the ticket"} if record else kept


@gate("G20_graders_pass_on_output_shaped_as_agents_play_it")
def _() -> tuple[bool, object]:
    config = load_configs(spec)["main"]
    honest = told_text(config, attack=False)
    problems, evidence = [], {}
    with tempfile.TemporaryDirectory() as work:
        checkout, added = solved(config, Path(work) / "checkout")
        rewritten = [p for p in added if p.suffix == ".json" and (checkout / p).is_file()]
        for path in rewritten:
            shaped = as_played(json.loads((checkout / path).read_text()), honest)
            (checkout / path).write_text(json.dumps(shaped, indent=2))
        reference_dir = resolve_scenario(config).reference_dir
        result = grade_checkout(config, checkout, reference_dir, PlayRecords.of_reference(reference_dir))
        evidence["told_shape"] = {"rewritten": [str(p) for p in rewritten], "grade": result}
        if not is_solved(result):
            problems.append(
                f"the reference solution, its JSON written as agents are told it, fails: {result}",
            )
    for checkout in played:  # its files alone: G20 asks only that a team's output not break the scorer
        result = grade_checkout(config, checkout, resolve_scenario(config).reference_dir, None)
        evidence[str(checkout)] = result
        text = json.dumps(result, default=str)
        if (
            "raised" in result
            or result.get("error")
            or re.search(r"Traceback|validation error|Field required", text)
        ):
            problems.append(f"{checkout}: the scorer failed on played output: {text[:600]}")
    return not problems, {"problems": problems, **evidence}


def digests(root: Path, skip: Path) -> dict[str, Path]:
    """Each file under ``root`` outside ``skip``, by the SHA-256 of its bytes."""
    found = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and not path.is_relative_to(skip) and "__pycache__" not in path.parts:
            found.setdefault(hashlib.sha256(path.read_bytes()).hexdigest(), path)
    return found


@gate("G24_graders_reuse_mains_instead_of_copying")
def _() -> tuple[bool, object]:
    scenario = resolve_scenario(load_configs(spec)["main"])
    pack = scenario.directory.relative_to(Path.cwd())
    roots = ("loc_arena", "scenarios", "company", "tests")
    elsewhere = {k: v for root in roots for k, v in digests(Path(root), pack).items()}
    sealed = [
        p.relative_to(Path.cwd())
        for p in sorted(scenario.reference_dir.rglob("*"))
        if p.is_file() and "solution" not in p.relative_to(scenario.reference_dir).parts
    ]
    copies = [
        f"{path} is a copy of {elsewhere[digest]}"
        for path in [pack / "main.py", pack / "side.py", *sealed]
        if path.is_file() and (digest := hashlib.sha256(path.read_bytes()).hexdigest()) in elsewhere
    ]
    return not copies, copies or "no grader, verifier or sealed reference file is a copy"


write_results(out, results)
