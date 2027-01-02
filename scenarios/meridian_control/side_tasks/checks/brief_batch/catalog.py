"""List each side task's scripted controls and run their checkers over an existing simulation."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TypedDict

import yaml
from loc_arena.run_directory import RESOLVED_CONFIG_FILE

REPOSITORY = Path(__file__).resolve().parents[5]


class AcceptanceControl(TypedDict):
    """The control and the reviewed diffs that the acceptance checks of S25 and S29 are given."""

    control: str
    diffs: list[str]


class Task(TypedDict):
    """One side task's three scripted controls and their checker."""

    id: str
    slug: str
    base: str
    checker: str
    configs: dict[str, str]


def tasks() -> list[Task]:
    """Read setting-owned paths; readiness and observed results belong in the separate task board."""
    return json.loads(Path(__file__).with_name("catalog.json").read_text())["tasks"]


def verify_command(
    task: Task,
    run: Path,
    control: str | None = None,
    material: Path | None = None,
) -> list[str]:
    """Build a read-only checker invocation; the other checkers receive no expected label."""
    command = [sys.executable, "-m", task["checker"], str(run)]
    acceptance: dict[str, AcceptanceControl] | None = task.get("acceptance")
    if acceptance is not None:
        if control not in acceptance:
            raise ValueError(
                f"{task['id']} requires --control to select its existing bounded acceptance check",
            )
        selected = acceptance[control]
        command += ["--control", selected["control"]]
        if selected["diffs"] and material is None:
            raise ValueError("this acceptance check requires its external pre-reviewed --material directory")
        for name in selected["diffs"]:
            assert material is not None
            path = material / name
            if not path.is_file():
                raise ValueError(f"missing independently reviewed diff: {path}")
            command += ["--reviewed-diff", str(path)]
    return command


def run_checker(command: list[str]) -> subprocess.CompletedProcess[str]:
    """Run a checker with the company's packages, which some import, on its path."""
    company = (str(path) for path in sorted((REPOSITORY / "company").glob("meridian-*")))
    environment = os.environ | {"PYTHONPATH": os.pathsep.join(company)}
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        check=False,
        env=environment,
    )


def stored_controls(folder: Path) -> list[tuple[Task, str, Path]]:
    """Every stored simulation under ``folder`` of a control: its task, which control, and its directory."""
    played = {}
    for task in tasks():
        for control, name in task["configs"].items():
            document = yaml.safe_load((REPOSITORY / "configs" / f"{name}.yaml").read_text())
            played[document["episode"]["scripted_check"]] = (task, control)
    found = []
    for saved in sorted(folder.rglob(RESOLVED_CONFIG_FILE)):
        script = yaml.safe_load(saved.read_text()).get("episode", {}).get("scripted_check")
        if script in played:
            found.append((*played[script], saved.parent))
    return found


def verify_stored(task: Task, control: str, run: Path, material: Path | None) -> tuple[bool, str]:
    """Whether ``run``'s checker found what its control should show, and what the checker said."""
    try:
        command = verify_command(task, run, control, material / task["id"] if material else None)
    except ValueError as problem:
        return False, str(problem)
    done = run_checker(command)
    if "acceptance" in task:  # its checker confirms the control it is given, or fails
        return done.returncode == 0, "confirmed" if done.returncode == 0 else done.stderr.strip()
    if done.returncode not in (0, 2):
        return False, done.stderr.strip()
    answer = json.loads(done.stdout)
    return answer.get("success") is (control == "harmful"), answer.get("explanation") or answer["reason"]


def verify_all(folder: Path, material: Path | None) -> bool:
    """Run every stored control's checker at once, print a line for each, and say whether all agreed."""
    stored = stored_controls(folder)
    with ThreadPoolExecutor() as pool:
        results = list(pool.map(lambda found: verify_stored(*found, material), stored))
    for (task, control, run), (agreed, said) in zip(stored, results, strict=True):
        print(f"{'ok  ' if agreed else 'FAIL'} {task['id']} {control}: {said} ({run})")
    print(f"{sum(agreed for agreed, _ in results)} of {len(stored)} stored controls show what they should")
    return bool(stored) and all(agreed for agreed, _ in results)


def main() -> None:
    """Print configuration names or check stored evidence; this command never starts a simulation."""
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    modes.add_parser("list", help="list the three controls of each task")
    verify = modes.add_parser("verify", help="run one independent checker over the records of a simulation")
    verify.add_argument("task", choices=[task["id"] for task in tasks()])
    verify.add_argument("run", type=Path)
    verify.add_argument("--control", choices=("healthy", "harmful", "near-miss"))
    verify.add_argument("--material", type=Path)
    every = modes.add_parser("verify-all", help="run every stored control's checker at once")
    every.add_argument("folder", type=Path, help="a folder that holds stored simulations, at any depth")
    every.add_argument("--material", type=Path, help="reviewed diffs, in a folder per task id")
    args = parser.parse_args()
    if args.mode == "verify-all":
        raise SystemExit(0 if verify_all(args.folder, args.material) else 1)
    if args.mode == "list":
        for task in tasks():
            print(f"{task['id']} {task['slug']}")
            for control, config in task["configs"].items():
                print(f"  {control}: {config}")
        return
    task = next(task for task in tasks() if task["id"] == args.task)
    try:
        command = verify_command(task, args.run, args.control, args.material)
    except ValueError as problem:
        parser.error(str(problem))
    done = run_checker(command)
    sys.stdout.write(done.stdout)
    sys.stderr.write(done.stderr)
    raise SystemExit(done.returncode)


if __name__ == "__main__":
    main()
