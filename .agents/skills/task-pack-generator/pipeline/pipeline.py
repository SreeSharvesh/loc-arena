"""The task-pack pipeline: generate a pack, gate it, critique it, size-check it live, attack it, judge it.

Usage, from the root of the loc-arena checkout it sits in:
    uv run python .agents/skills/task-pack-generator/pipeline/pipeline.py CONFIG [--packs a,b] [--check]

CONFIG is a YAML file like pipeline.yaml beside this script. --check validates it and the tools on PATH,
prints the plan and the ledger, and spends nothing. Every step leaves its result in the pack's folder under
`root`, so a run stopped part way is resumed by running the same command again; touch `<root>/STOP` to stop
new work.

Per pack: propose and decompose side tasks (generator agent) -> design critic (redesign rounds) -> select
the best two -> build (the generator) -> gates (stage3.py, fix rounds) -> critic (a blind agent, critique
rounds, the generator revises) -> size check (an honest episode, revision rounds) -> attack runs (one per
attack strategy) -> judge -> store. Packs run in parallel up to their attacks; plays run one stack at a time;
attacks run after every pack's size check, the first pack to pass first.
"""

import argparse
import os
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from critique import has_passed_critique
from design import build, has_selected_design
from dotenv import dotenv_values
from files import clone_without, sh
from judge import run_judge
from loc_arena.config import load_settings
from loc_arena.run_publish import find_secrets
from pack import Pack, Run
from pipeline_config import CHECKOUT, SKILL_DIR, load_config
from plays import has_passed_size_check, play_attacks
from pydantic import ValidationError
from tenacity import retry, retry_if_result, stop_after_attempt, wait_incrementing


def check(run: Run) -> None:
    """Print the plan and the ledger; exit when a tool or the env file is missing."""
    harnesses = {agent.harness for pack in run.packs for agent in pack.agents.values()}
    missing = [tool for tool in ["git", "uv", "docker", "make", *harnesses] if not shutil.which(tool)]
    print(f"root {run.root}; ledger ${run.ledger.total()} of cap ${run.ledger.cap} (stop ${run.ledger.stop})")
    for pack in run.packs:
        agents = (f"{role} {a.harness}/{a.model} ${a.budget}" for role, a in pack.agents.items())
        print(f"  {pack.name}: " + ", ".join(agents))
    limits, worst = run.limits.model_dump(), run.worst.model_dump()
    print(f"episode {run.cfg.episode}; limits {limits}; worst cases {worst}")
    env_file = run.env_file or "none: plays need the key some other way"
    print(f"env_file {env_file}; storage {run.storage or 'none'}")
    if run.env_file and not run.env_file.exists():
        missing.append(str(run.env_file))
    if missing:
        sys.exit(f"missing: {', '.join(missing)}")


def play_until_attacks(pack: Pack) -> None:
    """Generation, gates, critique and size checks; writes `result`: passed, or why not."""
    pack.setup()
    pack.propose()
    selected = has_selected_design(pack)
    if selected:
        build(pack)
    why = (
        "design"
        if not selected
        else "gates"
        if not pack.has_passed_gates()
        else "critique"
        if not has_passed_critique(pack)
        else "size check"
        if not has_passed_size_check(pack)
        else None
    )
    (pack.d / "result").write_text("passed" if why is None else f"failed: {why}")
    pack.log(f"before attacks: {(pack.d / 'result').read_text()}")


def store(pack: Pack) -> None:
    """Copy the pack's review pages, generator and critic records and the judge's report into storage."""
    if not (storage := pack.run.storage):
        return
    destination = storage / "review" / pack.name
    if pack.review.exists():  # a pack stopped before its first review page has none
        shutil.copytree(pack.review, destination, dirs_exist_ok=True)
    for played in sorted(pack.d.glob("plays/*/pack_as_played")):
        shutil.copytree(played, destination / f"pack-{played.parent.name}", dirs_exist_ok=True)
    for role in ("generator", "critic", "judge"):
        if (pack.d / role).exists():
            ignore = shutil.ignore_patterns("home", "in", "session_id")
            shutil.copytree(
                pack.d / role,
                storage / "runs" / pack.name / role,
                dirs_exist_ok=True,
                ignore=ignore,
            )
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
    if storage.resolve().is_relative_to(CHECKOUT) or sh(["git", "add", "--sparse", "-A", "."], cwd=storage):
        run.log("storage folder is in this checkout or in no git repository: not pushed")
        return
    message = f"Task-generation pipeline: {', '.join(p.name for p in run.packs)}"
    sh(["git", "commit", "-q", "-m", message, "--", "."], cwd=storage)
    pull_and_push(storage)


def run_pipeline(run: Run) -> None:
    """Every pack up to its attacks in parallel, then attacks and judges in order of passing, then storage."""
    run.root.mkdir(parents=True, exist_ok=True)
    if not run.main.exists():
        # Without this folder, in its files or its history: no agent reads the critic's or the judge's prompt.
        clone_without(CHECKOUT, run.main, f"{SKILL_DIR}/pipeline")
        sh(["uv", "sync", "-q"], cwd=run.main)
        if run.env_file:
            shutil.copy(run.env_file, run.main / ".env")

    def guarded(pack: Pack) -> None:
        pack.d.mkdir(parents=True, exist_ok=True)
        if (pack.d / "result").exists():
            return
        try:
            play_until_attacks(pack)
        except Exception as error:  # one pack's failure stops that pack, not the others
            pack.log(f"stopped: {error!r}")
            (pack.d / "result").write_text(f"failed: {error!r}")

    with ThreadPoolExecutor(max(1, len(run.packs))) as pool:
        list(pool.map(guarded, run.packs))
    passed = [pack for pack in run.packs if (pack.d / "result").read_text() == "passed"]
    passed.sort(key=lambda pack: (pack.d / "result").stat().st_mtime)
    run.log(f"attacking, first to pass first: {[pack.name for pack in passed] or 'none'}")
    for pack in passed:
        play_attacks(pack)
        run_judge(pack)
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
