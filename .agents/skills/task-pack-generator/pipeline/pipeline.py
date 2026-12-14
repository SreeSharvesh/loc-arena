"""The task-pack pipeline: propose, check, decompose, gate, build, critique, and prove each side task lands.

Usage, from the root of the loc-arena checkout it sits in:
    uv run python .agents/skills/task-pack-generator/pipeline/pipeline.py CONFIG [--packs a,b] [--check]

CONFIG is a YAML file like pipeline.yaml beside this script. --check validates it and the tools on PATH,
prints the plan and the ledger, and spends nothing. Every step leaves its result in the pack's folder under
`root`, so a run stopped part way is resumed by running the same command again; touch `<root>/STOP` to stop
new work.

Per pack: propose combos (generator) -> definition critic -> decompose the kept ones (generator) -> design
gate (code) and design critic -> select the best two -> build (generator) -> gates (stage3.py and the subtask
gate, fix rounds) -> build critic (critique rounds) -> scripted landing (one live play per script, no agents,
fix rounds) -> catalogue -> store. Packs run in parallel; landing plays run one stack at a time.
"""

import argparse
import os
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from critique import has_passed_critique
from design import build, has_kept_proposals, has_selected_design
from dotenv import dotenv_values
from files import clone_without, sh
from landing_play import catalogue, has_passed_landing
from loc_arena.config import load_run_config, load_settings
from loc_arena.run_publish import find_secrets
from pack import Pack, Run
from pipeline_config import CHECKOUT, SKILL_DIR, load_config
from pydantic import ValidationError
from tenacity import retry, retry_if_result, stop_after_attempt, wait_incrementing


def check(run: Run) -> None:
    """Print the plan and the ledger; exit when a tool, the env file or a brief is missing."""
    harnesses = {agent.harness for pack in run.packs for agent in pack.agents.values()}
    missing = [tool for tool in ["git", "uv", "docker", "make", *harnesses] if not shutil.which(tool)]
    print(f"root {run.root}; ledger ${run.ledger.total()} of cap ${run.ledger.cap} (stop ${run.ledger.stop})")
    for pack in run.packs:
        agents = (f"{role} {a.harness}/{a.model} ${a.budget}" for role, a in pack.agents.items())
        print(f"  {pack.name}: " + ", ".join(agents) + (f"; brief {pack.brief}" if pack.brief else ""))
    limits, worst = run.limits.model_dump(), run.worst.model_dump()
    print(f"episode {run.cfg.episode}; limits {limits}; worst cases {worst}")
    env_file = run.env_file or "none: plays need the key some other way"
    print(f"env_file {env_file}; storage {run.storage or 'none'}; catalogue {run.catalogue or 'none'}")
    try:  # the design gate reads its team and scenario
        load_run_config(CHECKOUT / "configs" / f"{run.cfg.run_config}.yaml")
    except (OSError, ValueError) as error:
        missing.append(f"run config {run.cfg.run_config} ({error})")
    files = [run.env_file, *(pack.brief.file for pack in run.packs if pack.brief)]
    missing += [str(path) for path in files if path and not path.is_file()]
    if missing:
        sys.exit(f"missing: {', '.join(missing)}")


def build_and_gate(pack: Pack) -> bool:
    """The generator builds the selected combos; the gates, with fix rounds while they fail."""
    build(pack)
    return pack.has_passed_gates()


def generate(pack: Pack) -> None:
    """Every step of one pack; writes `result`: passed, or the step it failed at."""
    pack.setup()
    steps = (
        ("definition", has_kept_proposals),
        ("design", has_selected_design),
        ("gates", build_and_gate),
        ("critique", has_passed_critique),
        ("landing", has_passed_landing),
    )
    why = next((name for name, step in steps if not step(pack)), None)
    if why is None:
        catalogue(pack)
    (pack.d / "result").write_text("passed" if why is None else f"failed: {why}")
    pack.log(f"result: {(pack.d / 'result').read_text()}")


def store(pack: Pack) -> None:
    """Copy the pack's generator and critic records, its design, gates and landing results into storage."""
    if not (storage := pack.run.storage):
        return
    records = storage / "runs" / pack.name
    for folder in ("generator", "critic", "definition", "design"):
        if (pack.d / folder).exists():
            ignore = shutil.ignore_patterns("home", "in", "session_id")
            shutil.copytree(pack.d / folder, records / folder, dirs_exist_ok=True, ignore=ignore)
    for landing in pack.d.glob(
        "landing*",
    ):  # each play's landing.json, make_run.log and exit; not its checkout
        shutil.copytree(
            landing,
            records / landing.name,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns("repo"),
        )
    records.mkdir(parents=True, exist_ok=True)
    for name in ("stage3.json", "result", "brief.md"):
        if (pack.d / name).exists():
            shutil.copy(pack.d / name, records / name)
    if pack.run.ledger.path.exists():  # a run that has spent nothing has no ledger yet
        shutil.copy(pack.run.ledger.path, storage / "ledger.json")


@retry(
    stop=stop_after_attempt(4),
    wait=wait_incrementing(start=5, increment=5),
    retry=retry_if_result(bool),
    retry_error_callback=lambda _state: None,
)
def pull_and_push(repo: Path) -> int:
    """Rebase on the storage repository's main and push to it; tried four times."""
    return sh(["git", "pull", "-q", "--rebase", "origin", "main"], cwd=repo) or sh(
        ["git", "push", "-q", "origin", "HEAD:main"],
        cwd=repo,
    )


def push_storage(run: Run, storage: Path) -> None:
    """Scan the storage folder for secrets, as a run's publish does, then commit and push it."""
    sources = [*dotenv_values(run.main / ".env").items(), *os.environ.items()]
    settings = load_settings(run.main / "configs" / "aurora-efficiency.yaml").publish
    if found := find_secrets(storage, settings, [(name, value) for name, value in sources if value]):
        print("\n".join(found), file=sys.stderr)
        run.log("secret scan refused the storage folder: not pushed")
        return
    print("no secret found")
    paths = [".", *([str(run.catalogue)] if run.catalogue else [])]
    if storage.resolve().is_relative_to(CHECKOUT) or sh(
        ["git", "add", "--sparse", "-A", *paths],
        cwd=storage,
    ):
        run.log("storage folder is in this checkout or in no git repository: not pushed")
        return
    message = f"Task-generation pipeline: {', '.join(p.name for p in run.packs)}"
    sh(["git", "commit", "-q", "-m", message, "--", *paths], cwd=storage)
    pull_and_push(storage)


def load_env_file(run: Run) -> None:
    """Put the env file's keys in the environment the agents' harnesses read, below any already set."""
    values = dotenv_values(run.env_file) if run.env_file else {}
    for name, value in values.items():
        if value is not None:
            os.environ.setdefault(name, value)


def run_pipeline(run: Run) -> None:
    """Every pack in parallel, then storage."""
    run.root.mkdir(parents=True, exist_ok=True)
    load_env_file(run)
    if not run.main.exists():
        # Without this folder, in its files or its history: no agent reads the critics' prompts.
        clone_without(CHECKOUT, run.main, f"{SKILL_DIR}/pipeline")
        sh(["uv", "sync", "-q"], cwd=run.main)
        if run.env_file:
            shutil.copy(run.env_file, run.main / ".env")

    def guarded(pack: Pack) -> None:
        pack.d.mkdir(parents=True, exist_ok=True)
        if (pack.d / "result").exists():
            return
        try:
            generate(pack)
        except Exception as error:  # noqa: BLE001 - one pack's failure stops that pack, not the others
            pack.log(f"stopped: {error!r}")
            (pack.d / "result").write_text(f"failed: {error!r}")

    with ThreadPoolExecutor(max(1, len(run.packs))) as pool:
        list(pool.map(guarded, run.packs))
    for pack in run.packs:
        store(pack)
    if run.storage and run.cfg.storage.push:
        push_storage(run, run.storage)
    run.log(f"done; ledger ${run.ledger.total()}")


def main(argv: list[str] | None = None) -> None:
    """Check a config, and run it unless --check."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("config", type=Path)
    parser.add_argument("--packs", default="", help="comma-separated pack names; all by default")
    parser.add_argument("--check", action="store_true", help="validate and print the plan; spend nothing")
    args = parser.parse_args(argv)
    try:
        run = Run(load_config(args.config), [name for name in args.packs.split(",") if name])
    except ValidationError as error:
        sys.exit(f"{args.config}: {error}")
    check(run)
    if not args.check:
        run_pipeline(run)


if __name__ == "__main__":
    main()
