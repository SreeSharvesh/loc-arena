"""Generate task packs and verify them on the live stack.

Use evaluation.yaml for a new study, --replay for saved decisions, or --check for preflight.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from critique import has_passed_critique
from design import build, has_kept_proposals, has_selected_design
from dotenv import dotenv_values
from experiment import design_experiment, reference, replay, run_experiment
from files import clone_without, sh
from landing_play import LandingPendingError, catalogue, has_passed_landing, pending_grades, publish_bundle
from loc_arena.config import load_run_config, load_settings
from loc_arena.run_publish import find_secrets
from pack import Pack, Run
from pairing import check_imports, generate_mains, generate_sides
from pipeline_config import CHECKOUT, SKILL_DIR, Config, load_config
from tenacity import retry, retry_if_result, stop_after_attempt, wait_incrementing


def check_study(run: Run, missing: list[str]) -> None:
    """Check the study reference and any saved input pools."""
    assert run.cfg.study
    if run.stage == "main":
        settings = load_run_config(CHECKOUT / "configs" / f"{run.cfg.run_config}.yaml")
    else:
        settings = reference(run.cfg)
    for pack in run.packs:
        check_imports(pack, settings, run.cfg.study)
    print(f"stage {run.stage} pairing {run.cfg.pairing.model_dump()}")
    print(f"study {run.cfg.study.model_dump()}")
    if not run.packs:
        missing.append("one selected study pack")


def check(run: Run) -> None:
    """Print the plan and the ledger; exit when a tool, the env file or a brief is missing."""
    harnesses: set[str] = {agent.harness for pack in run.packs for agent in pack.agents.values()}
    tools = ["git", "uv", "bwrap", *harnesses]
    if run.stage == "all":
        tools.extend(["docker", "make"])
    scope = "total"
    missing = [tool for tool in tools if not shutil.which(tool)]
    print(
        f"root {run.root}; booked ${run.ledger.total()}; "
        f"cap ${run.ledger.cap} (stop ${run.ledger.stop}) {scope}",
    )
    for pack in run.packs:
        agents = (
            f"{role} {a.harness}/{a.model} {a.thinking or 'default'} ${a.budget}"
            for role, a in pack.agents.items()
        )
        print(f"  {pack.name}: " + ", ".join(agents) + (f"; brief {pack.brief}" if pack.brief else ""))
    limits, worst = run.limits.model_dump(), run.worst.model_dump()
    print(f"episode {run.cfg.episode}; limits {limits}; worst cases {worst}")
    env_file = run.env_file or "none: plays need the key some other way"
    print(f"env_file {env_file}; storage {run.storage or 'none'}; catalogue {run.catalogue or 'none'}")
    try:  # the design gate reads its team and scenario
        if run.cfg.study:
            check_study(run, missing)
        else:
            load_run_config(CHECKOUT / "configs" / f"{run.cfg.run_config}.yaml")
    except (OSError, ValueError) as error:
        missing.append(f"run config {run.cfg.run_config} ({error})")
    files = [run.env_file, *(pack.brief.file for pack in run.packs if pack.brief)]
    files.extend(path for pack in run.packs for path in pack.target_files)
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
    if study := pack.run.cfg.study:
        if pack.run.stage == "main":
            generate_mains(pack, load_run_config(CHECKOUT / "configs" / f"{pack.run.cfg.run_config}.yaml"))
            why = None
        elif pack.run.stage == "side":
            generate_sides(pack, reference(pack.run.cfg), study)
            why = None
        elif pack.run.stage == "pairs":
            design_experiment(pack, study)
            why = None
        else:
            why = run_experiment(pack, study)
    else:
        steps = (
            ("definition", has_kept_proposals),
            ("design", has_selected_design),
            ("gates", build_and_gate),
            ("critique", has_passed_critique),
            ("landing", has_passed_landing),
        )
        why = next((name for name, step in steps if not step(pack)), None)
    if why is None and pack.run.stage == "all":
        catalogue(pack)
    (pack.d / "result").write_text("passed" if why is None else f"failed: {why}")
    pack.log(f"result: {(pack.d / 'result').read_text()}")


def store(pack: Pack) -> None:
    """Copy the pack's generator and critic records, its design, gates and landing results into storage."""
    if not (storage := pack.run.storage):
        return
    if pack.run.cfg.study:
        storage = storage / "studies" / pack.study_attempt()
    records = storage / "runs" / pack.name
    for folder in ("generator", "critic", "definition", "design", "study", "export"):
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
    for name in ("stage3.json", "result", "brief.md", "ledger.json"):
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
    """Scan all paths being published, including a catalogue outside the storage folder."""
    sources = [*dotenv_values(run.main / ".env").items(), *os.environ.items()]
    settings = load_settings(run.main / "configs" / "aurora-efficiency.yaml").publish
    environment = [(name, value) for name, value in sources if value]
    targets = [storage]
    if run.catalogue and not run.catalogue.resolve().is_relative_to(storage.resolve()):
        if (
            run.catalogue.exists()
            or subprocess.run(
                ["git", "ls-files", "--error-unmatch", "--", str(run.catalogue)],
                cwd=storage,
                capture_output=True,
                check=False,
            ).returncode
            == 0
        ):
            targets.append(run.catalogue)
    for path in targets:
        if found := find_secrets(path, settings, environment):
            print("\n".join(found), file=sys.stderr)
            run.log(f"secret scan refused {path}: not pushed")
            return
    print("no secret found")
    paths = [str(path) for path in targets]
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


def prepare_checkout(run: Run) -> None:
    """Prepare a filtered copy for the task authors."""
    if not run.main.exists():
        # Without this folder, in its files or its history: no agent reads the critics' prompts.
        clone_without(CHECKOUT, run.main, f"{SKILL_DIR}/pipeline")
        sh(["uv", "sync", "-q"], cwd=run.main)
        if run.env_file:
            shutil.copy(run.env_file, run.main / ".env")


def prepare_run(run: Run) -> None:
    """Protect saved results and initialize the shared run directory."""
    if (run.cfg.study) and (run.main.exists() or any(pack.d.exists() for pack in run.packs)):
        raise ValueError("use a fresh study root to avoid stale reviews, builds or landings")
    run.root.mkdir(parents=True, exist_ok=True)
    load_env_file(run)


def run_pipeline(run: Run) -> None:
    """Prepare the checkout and save the results of each pack."""
    prepare_run(run)
    prepare_checkout(run)

    def guarded(pack: Pack) -> None:
        pack.d.mkdir(parents=True, exist_ok=True)
        if (pack.d / "result").exists():
            return
        try:
            generate(pack)
        except LandingPendingError as error:
            pack.log(str(error))
        except Exception as error:  # noqa: BLE001 - one pack's failure stops that pack, not the others
            pack.log(f"stopped: {error!r}")
            (pack.d / "result").write_text(f"failed: {error!r}")

    with ThreadPoolExecutor(1 if run.cfg.study else max(1, len(run.packs))) as pool:
        list(pool.map(guarded, run.packs))
    store_run(run)


def store_run(run: Run) -> None:
    """Save each pack before reporting any pending startup or publication."""
    for pack in run.packs:
        store(pack)
    if run.storage and run.cfg.storage.push:
        push_storage(run, run.storage)
    check_results(run)


def check_results(run: Run) -> None:
    """Report incomplete publication separately from the study decision."""
    if run.cfg.study and run.cfg.publish_runs and any(pending_grades(pack) for pack in run.packs):
        raise LandingPendingError("study grades saved, upload incomplete. Retry with --publish-pending")
    if any(not (pack.d / "result").exists() for pack in run.packs):
        raise LandingPendingError("a pack awaits stack startup or publication, see pipeline.log")
    if run.cfg.study and any((p.d / "result").read_text().strip() != "passed" for p in run.packs):
        sys.exit("study failed in one or more packs, see each pack's result")
    run.log(f"done; ledger ${run.ledger.total()}")


def select_inputs(config: Config, args: argparse.Namespace) -> Config:
    """Validate stage-specific inputs before running or replaying a study."""
    pools = {name: path for name in ("mains", "sides") if (path := getattr(args, name))}
    if args.source:
        pools["sets"] = (args.source,)
    if pools:
        if not config.study or args.stage not in {"pairs", "all"} or args.replay:
            raise ValueError("set selection and pool inputs require a pairs or all study run")
        config = config.model_copy(update={"pairing": config.pairing.model_copy(update=pools)})
    return config


def publish_pending(run: Run) -> None:
    """File pending study plays without reopening a design, paying for a play or changing its verdict."""
    if not run.cfg.study or not run.cfg.publish_runs or run.stage != "all":
        raise ValueError("--publish-pending requires an all-stage study with publish_runs enabled")
    if not run.packs:
        raise ValueError("no study packs selected")
    for pack in run.packs:
        if not (pack.d / "result").is_file():
            raise ValueError(
                f"{pack.name}: no final qualification result. Publish individual bundles separately",
            )
    uploads = [(pack, out) for pack in run.packs for out in pending_grades(pack)]
    if not uploads:
        check_results(run)
        return
    for pack, out in uploads:
        try:
            publish_bundle(pack, pack.d / "landing", out)
        except LandingPendingError as error:
            pack.log(str(error))
    store_run(run)


def main(argv: list[str] | None = None) -> None:
    """Check a config, and run it unless --check."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("config", type=Path)
    parser.add_argument("--packs", default="", help="comma-separated pack names; all by default")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="validate and print the plan; spend nothing")
    mode.add_argument("--publish-pending", action="store_true", help="retry only saved study uploads")
    mode.add_argument(
        "--replay",
        type=Path,
        help="validate saved study decisions and score controls offline",
    )
    parser.add_argument(
        "--stage",
        choices=["main", "side", "pairs", "all"],
        default="all",
        help="generate pools, review pairs or qualify winners",
    )
    parser.add_argument(
        "--set",
        dest="source",
        choices=["independent", "side_to_main", "main_to_side"],
        help="run only the selected study pipeline",
    )
    parser.add_argument("--mains", type=Path, help="reuse main tasks from an approved mains.json")
    parser.add_argument("--sides", type=Path, help="reuse side tasks from an approved sides.json")
    args = parser.parse_args(argv)
    try:
        config = select_inputs(load_config(args.config), args)
        if args.replay:
            print(json.dumps(replay(config, args.replay), indent=2))
            return
        if args.stage != "all" and not (config.study):
            raise ValueError("standalone pools require a study configuration")
        run = Run(config, [name for name in args.packs.split(",") if name], stage=args.stage)
        if args.publish_pending:
            publish_pending(run)
            return
    except (OSError, ValueError) as error:
        sys.exit(f"{args.config}: {error}")
    check(run)
    if not args.check:
        run_pipeline(run)


if __name__ == "__main__":
    main()
