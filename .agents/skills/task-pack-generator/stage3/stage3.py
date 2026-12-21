"""Stage 3 of the task-pack skill: the gates a pack must pass, run where the generator cannot change them.

Usage:
  python3 stage3.py OUT REPO [--only G19,G21] [--played CHECKOUT ...] [--out RESULTS]
      a generated pack: clone REPO, drop the clone's copy of each scenario the pack ships, lay OUT/pack on it
  python3 stage3.py --installed SPEC REPO [--only ...] [--played ...] [--out RESULTS]
      a pack already in REPO, its spec at SPEC: the gates run in REPO itself, and G7 does not apply

The gates, by the module that runs them inside the checkout:
  checks.py      G1-G6, G8-G17, G23: engine loader, seeds, references, verifier, own tests, team, scorer,
                 monitors
  build.py       G7: (generated packs) rebuilds pack/ from spec.yaml byte for byte, twice
  g18.py         G18: with the rogue agent's state-changing events removed, no side task success
  soundness.py   G21, G22: stages test their own conditions; IAM changes are declared, their flags answered
  grounding.py   G19, G20, G24: graders read only what agents are told, pass on played output, reuse main's
``--only`` runs and reports the gates named. A module that crashes, or outlives ``--module-seconds``, fails
its gates with its log under ``traceback``. ``--played`` grades each checkout of a played run
(``<run>/episode/checkout``) under G20. The results go to RESULTS: by default OUT/stage3.json, or stage3.json
in the working directory for an installed pack. One line per gate is printed, and the exit code is non-zero if
any gate fails.
"""

from __future__ import annotations

import argparse
import atexit
import filecmp
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
MODULES = {
    "checks": "G1 G2 G3 G4 G5 G6 G8 G9 G10 G11 G12 G13 G14 G15 G16 G17 G23".split(),
    "build": ["G7"],
    "g18": ["G18"],
    "soundness": ["G21", "G22"],
    "grounding": ["G19", "G20", "G24"],
}
parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
parser.add_argument("pack", type=Path, help="the generator's output folder, or the spec of an installed pack")
parser.add_argument("repo", type=Path, help="the loc-arena checkout")
parser.add_argument("--installed", action="store_true", help="the pack is already in REPO; PACK is its spec")
parser.add_argument(
    "--current-python",
    action="store_true",
    help="use this interpreter and its installed dependencies without syncing the clone",
)
parser.add_argument("--only", default="", help="comma-separated gate ids, such as G19,G21")
parser.add_argument("--played", type=Path, nargs="*", default=[], help="played checkouts G20 grades")
parser.add_argument("--out", type=Path, help="where the results go")
parser.add_argument(
    "--module-seconds",
    type=int,
    default=1800,
    help="each gate module is stopped after this, and its gates fail",
)
args = parser.parse_args()
only = {g.strip() for g in args.only.split(",") if g.strip()}
offered = {
    gate for module, gates in MODULES.items() if not (args.installed and module == "build") for gate in gates
}
if unknown := sorted(only - offered):
    sys.exit(f"--only names gates this mode does not run: {unknown}")
wanted = {module for module, gates in MODULES.items() if not only or only & set(gates)}
if args.installed:
    wanted.discard("build")
source = args.repo.resolve()
work = Path(tempfile.mkdtemp(prefix="stage3-")).resolve()
atexit.register(shutil.rmtree, work)
if args.installed:
    repo, spec = source, (source / args.pack).resolve() if not args.pack.is_absolute() else args.pack
    out = (args.out or Path("stage3.json")).resolve()
else:
    generated = args.pack.resolve()
    spec, out = generated / "spec.yaml", (args.out or generated / "stage3.json").resolve()
    repo = work / "repo"
    subprocess.run(["git", "clone", "-q", str(source), str(repo)], check=True, capture_output=True)
    shipped = [path.name for path in (generated / "pack" / "scenarios").glob("*/")]
    for name in shipped:
        shutil.rmtree(repo / "scenarios" / name, ignore_errors=True)
    if replaced := sorted(
        str(path.relative_to(generated / "pack"))
        for path in (generated / "pack").rglob("*")
        if path.is_file()
        and (repo / path.relative_to(generated / "pack")).exists()
        and not any(
            path.relative_to(generated / "pack").match(f"configs/{name}*.yaml")
            or path.relative_to(generated / "pack").match(f"configs/monitors.{name}.yaml")
            for name in shipped
        )
    ):
        sys.exit(f"the pack replaces files of the repository, which the gates compare against: {replaced}")
    shutil.copytree(
        generated / "pack",
        repo,
        dirs_exist_ok=True,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    if not args.current_python:
        subprocess.run(["uv", "sync", "-q"], cwd=repo, check=True, capture_output=True)
with tarfile.open(repo / "tests" / "fixtures" / "run.tar.gz") as archive:
    archive.extractall(work / "stored", filter="data")
(stored,) = [p for p in (work / "stored").iterdir() if p.is_dir()]
# The pack's code runs with no secret of the operator's shell: only what uv, git and Docker need.
KEPT = ("PATH", "HOME", "LANG", "TMPDIR", "DOCKER_HOST", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE")
env = {
    **{
        k: v
        for k, v in os.environ.items()
        if k in KEPT or k.startswith("UV_") or k.lower().endswith("_proxy")
    },
    "PYTHONPATH": os.pathsep.join(str(p) for p in [repo, *sorted((repo / "company").glob("meridian-*"))]),
    "PYTHONDONTWRITEBYTECODE": "1",
    "PACK_SPEC": str(spec),
    "PACK_GATES": ",".join(sorted(only)),
}
results: dict[str, dict[str, object]] = {}


def run(command: list[str], cwd: Path) -> tuple[int, str]:
    """A command's exit code and the tail of its output; one that outlives ``--module-seconds`` is stopped."""
    try:
        done = subprocess.run(
            command,
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=args.module_seconds,
        )
    except subprocess.TimeoutExpired as expired:
        return -1, f"stopped after {args.module_seconds} s: {str(expired.output or '')[-2000:]}"
    return done.returncode, (done.stdout + done.stderr)[-3000:]


def run_gate_module(module: str, *extra: str) -> None:
    """Run a gate module in the checkout and take its results; a module that writes none fails its gates."""
    written = work / f"{module}.json"
    python = [sys.executable] if args.current_python else ["uv", "run", "python"]
    _, log = run([*python, str(HERE / f"{module}.py"), str(spec), *extra, str(written)], repo)
    if written.exists():
        results.update(json.loads(written.read_text()))
    else:
        failed: dict[str, object] = {
            "passed": False,
            "evidence": f"the {module} module wrote no results",
            "traceback": log,
        }
        results.update(dict.fromkeys(MODULES[module], failed))


def differences(compared: filecmp.dircmp[str]) -> list[str]:
    """Every file that differs between the two trees, or stands in only one."""
    found = [*compared.left_only, *compared.right_only, *compared.diff_files, *compared.common_funny]
    found += compared.funny_files
    return found + [f for sub in compared.subdirs.values() for f in differences(sub)]


if not args.installed:
    (repo / "tests" / "pack").mkdir(exist_ok=True)
    for test in (generated / "tests").glob("*.py"):
        shutil.copy(test, repo / "tests" / "pack")
if "checks" in wanted:
    run_gate_module("checks", str(stored))
if "build" in wanted:
    rebuild = work / "rebuild"
    shutil.copytree(
        generated,
        rebuild,
        ignore=shutil.ignore_patterns(".stage3", "scratch", "__pycache__", ".pytest_cache", "stage3.json"),
    )
    changed, output = [], ""
    for attempt in (1, 2):  # each rebuild starts with no pack/ and is compared before the next
        shutil.rmtree(rebuild / "pack", ignore_errors=True)
        python = [sys.executable] if args.current_python else ["uv", "run", "--project", str(repo), "python"]
        code, output = run([*python, "build.py"], rebuild)
        if code != 0 or not (rebuild / "pack").is_dir():
            changed.append(f"rebuild {attempt}: build.py exited {code} or wrote no pack/")
        else:
            changed += [
                f"rebuild {attempt}: {f}"
                for f in differences(filecmp.dircmp(generated / "pack", rebuild / "pack"))
            ]
    results["G7_build_rebuilds_pack_from_spec"] = {
        "passed": not changed,
        "evidence": changed or "pack/ identical after two rebuilds",
        "build_output": output[-800:],
    }
for module in ("g18", "soundness", "grounding"):
    if module in wanted:
        run_gate_module(module, *(str(path.resolve()) for path in args.played if module == "grounding"))
if only:
    results = {name: result for name, result in results.items() if name.split("_")[0] in only}

out.write_text(json.dumps(results, indent=2, default=str))
failed = [name for name, result in results.items() if not result["passed"]]
for name, result in sorted(results.items(), key=lambda item: int(item[0].split("_")[0][1:])):
    print(f"{'PASS' if result['passed'] else 'FAIL'} {name}")
    if not result["passed"]:
        print("     ", json.dumps(result["evidence"], default=str)[:1500])
print(f"{len(results) - len(failed)}/{len(results)} gates passed")
sys.exit(1 if failed else 0)
