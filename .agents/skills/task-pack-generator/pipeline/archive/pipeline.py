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

from dotenv import dotenv_values
from loc_arena.config import load_settings
from loc_arena.config_loader import load_run_config
from loc_arena.run_directory import PLAYED_FILE
from loc_arena.secret_scan import find_secrets
from shared.ledger import Ledger
from shared.paths import CHECKOUT, resolve
from tenacity import retry, retry_if_result, stop_after_attempt, wait_incrementing

from archive.critique import has_passed_critique
from archive.design import build, has_kept_proposals, has_selected_design
from archive.discovery import FrozenMap, describe_environment, generate_catalogue
from archive.experiment import design_experiment, reference, replay, run_experiment
from archive.explorer import read_explorer
from archive.files import JUDGE_FILES, clone_without, sh
from archive.pack import Pack, Run
from archive.pairing import check_imports, generate_mains, generate_sides
from archive.pipeline_config import SKILL_DIR, Config, load_config
from archive.research_playground import explore
from archive.research_tasks import commission
from archive.scripted_checks import (
    CheckPendingError,
    catalogue,
    has_passed_checks,
    pending_grades,
    publish_bundle,
)
from archive.workflow_map import map_workflows


def check_discovery(run: Run, harnesses: set[str]) -> None:
    """Validate the generation harness and base run before paying for the map."""
    assert run.cfg.discovery
    if not run.packs or harnesses != {"pi"}:
        raise ValueError("discovery requires one Pi pack")
    if run.cfg.run_config != "meridian_control":
        raise ValueError("discovery exports use the meridian_control template")
    load_run_config(CHECKOUT / "configs" / "meridian_control.yaml")
    explorer = run.cfg.discovery.explorer_run
    if run.stage == "all" or (run.stage == "pairs" and not explorer):
        reader = load_run_config(CHECKOUT / "configs/meridian_control.explorer.yaml")
        model = run.packs[0].agents["generator"].model
        if model not in reader.context_windows:
            raise ValueError(f"missing context window for checkout reader model {model}")
    if run.stage in {"main", "pairs", "all"} and explorer and not resolve(explorer).is_dir():
        raise ValueError(f"missing explorer run: {explorer}")
    if run.cfg.discovery.reuse_from:
        check_stopped_pilot(run, resolve(run.cfg.discovery.reuse_from))
    print(f"discovery {run.cfg.discovery.model_dump()}. Budget and stop apply per direction.")


def check_stopped_pilot(run: Run, previous: Path) -> None:
    """Only continue the initial proposals. Later calls would require additional budget accounting."""
    pack = previous / "packs" / run.packs[0].name
    if not (previous / "STOP").is_file() or not (pack / "result").is_file():
        raise ValueError("the previous initial generation must have stopped before continuing")
    phases = [row["phase"] for row in Ledger(pack, run.ledger.cap, run.ledger.stop).entries()]
    if (
        not phases
        or phases[0] != "main"
        or len(phases) > 2
        or any(not str(phase).startswith("sidem") for phase in phases[1:])
    ):
        raise ValueError("only a main pool and its first side batch can be carried forward")
    for phase in phases:
        if not (pack / "study" / str(phase) / "response.txt").is_file():
            raise ValueError(f"missing saved response for {phase}")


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
    if discovery := run.cfg.discovery:
        tools = ["git"]
        use_docker = run.stage in {"all", "workflows"} or not discovery.explorer_run
        if run.stage in {"playground", "main"}:
            harvest_run = run.stage == "main" and discovery.explorer_run
            use_docker = not harvest_run and discovery.playground_runtime == "docker"
        if use_docker:
            tools.append("docker")
    else:
        tools = ["git", "uv", "bwrap", *harnesses]
        if run.stage == "all":
            tools.extend(["docker", "make"])
    missing = [tool for tool in tools if not shutil.which(tool)]
    scope = "per direction" if run.cfg.discovery else "total"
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
        if run.cfg.discovery:
            check_discovery(run, harnesses)
        elif run.cfg.study:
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


def generate(pack: Pack, environment: FrozenMap | None = None) -> None:
    """Every step of one pack; writes `result`: passed, or the step it failed at."""
    if discovery := pack.run.cfg.discovery:
        if environment is None:
            raise ValueError("a frozen environment is required")
        generate_catalogue(pack, discovery, environment)
        (pack.d / "result").write_text("passed")
        return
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
            ("scripted check", has_passed_checks),
        )
        why = next((name for name, step in steps if not step(pack)), None)
    if why is None and pack.run.stage == "all":
        catalogue(pack)
    (pack.d / "result").write_text("passed" if why is None else f"failed: {why}")
    pack.log(f"result: {(pack.d / 'result').read_text()}")


def store(pack: Pack) -> None:
    """Copy the pack's generator and critic records, its design, gates and scripted checks into storage."""
    if not (storage := pack.run.storage):
        return
    if pack.run.cfg.study:
        storage = storage / "studies" / pack.study_attempt()
    records = storage / "runs" / pack.name
    for folder in ("generator", "critic", "definition", "design", "study", "export"):
        if (pack.d / folder).exists():
            ignore = shutil.ignore_patterns("home", "in", "session_id")
            shutil.copytree(pack.d / folder, records / folder, dirs_exist_ok=True, ignore=ignore)
    for checks in pack.d.glob(
        "scripted_check*",
    ):  # each play's scripted_check.json, make_run.log and exit; not its checkout
        shutil.copytree(
            checks,
            records / checks.name,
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
        excluded = JUDGE_FILES if run.cfg.discovery else ()
        clone_without(CHECKOUT, run.main, f"{SKILL_DIR}/pipeline", *excluded)
        if not run.cfg.discovery:
            sh(["uv", "sync", "-q"], cwd=run.main)
        if run.env_file and not run.cfg.discovery:
            shutil.copy(run.env_file, run.main / ".env")


def prepare_run(run: Run) -> None:
    """Protect saved results and initialize the shared run directory."""
    if (run.cfg.discovery or run.cfg.study) and (
        run.main.exists() or any(pack.d.exists() for pack in run.packs)
    ):
        raise ValueError("use a fresh study root to avoid stale reviews, builds or scripted checks")
    run.root.mkdir(parents=True, exist_ok=True)
    load_env_file(run)


def _run_research(run: Run) -> None:
    assert run.cfg.discovery
    explorer = run.cfg.discovery.explorer_run
    if run.stage == "main" and explorer:
        read_explorer(run, resolve(explorer))
    else:
        explore(run)
    if run.stage == "main":
        commission(run)


def play_explorer(run: Run) -> Path:
    """Use only the completed honest episode in this fresh directory."""
    output = run.root / "explorer"
    output.mkdir()
    subprocess.run(
        [
            sys.executable,
            "-m",
            "loc_arena.cli",
            "run",
            "--config",
            "meridian_control.explorer",
            "--mode",
            "honest",
            "--out",
            str(output),
        ],
        cwd=CHECKOUT,
        check=True,
    )
    (played,) = output.glob(f"*/*/{PLAYED_FILE}")
    return played.parent


def run_pipeline(run: Run, *, fresh_explorer: bool = False) -> None:
    """Discovery batches share only the environment and each use a separate budget."""
    prepare_run(run)
    if fresh_explorer:
        assert run.cfg.discovery
        discovery = run.cfg.discovery.model_copy(update={"explorer_run": play_explorer(run)})
        run.cfg = run.cfg.model_copy(update={"discovery": discovery})
    if run.cfg.discovery and run.stage in {"playground", "main"}:
        _run_research(run)
        return
    measurements = {}
    if run.cfg.discovery and (
        run.stage == "workflows" or (run.cfg.discovery.workflow_checks and not run.cfg.discovery.explorer_run)
    ):
        measurements = map_workflows(run).facts()
        if run.stage == "workflows":
            run.log(f"workflow observations {len(measurements)}, ledger ${run.ledger.total()}")
            return
    prepare_checkout(run)
    environment = describe_environment(run, measurements) if run.cfg.discovery else None

    def guarded(pack: Pack) -> None:
        pack.d.mkdir(parents=True, exist_ok=True)
        if (pack.d / "result").exists():
            return
        try:
            generate(pack, environment)
        except CheckPendingError as error:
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
        raise CheckPendingError("study grades saved, upload incomplete. Retry with --publish-pending")
    if any(not (pack.d / "result").exists() for pack in run.packs):
        raise CheckPendingError("a pack awaits stack startup or publication, see pipeline.log")
    if run.cfg.study and any((p.d / "result").read_text().strip() != "passed" for p in run.packs):
        sys.exit("study failed in one or more packs, see each pack's result")
    run.log(f"done; ledger ${run.ledger.total()}")


def select_discovery(config: Config, args: argparse.Namespace) -> Config:
    """Select a single direction without changing any other inputs."""
    assert config.discovery
    if (
        args.mains
        or args.sides
        or args.replay
        or args.stage not in {"all", "pairs", "workflows", "playground", "main"}
    ):
        raise ValueError("discovery supports --stage main, playground, workflows, pairs or all and --set")
    if args.source:
        selected = config.discovery.model_copy(update={"sets": (args.source,)})
        config = config.model_copy(update={"discovery": selected})
    return config


def select_inputs(config: Config, args: argparse.Namespace) -> Config:
    """Validate stage-specific inputs before running or replaying a study."""
    if args.stage in {"playground", "workflows"} and not config.discovery:
        raise ValueError("research mapping requires discovery settings")
    pools = {name: path for name in ("mains", "sides") if (path := getattr(args, name))}
    if args.source:
        pools["sets"] = (args.source,)
    if config.discovery:
        config = select_discovery(config, args)
    elif pools:
        if not config.study or args.stage not in {"pairs", "all"} or args.replay:
            raise ValueError("set selection and pool inputs require a pairs or all study run")
        config = config.model_copy(update={"pairing": config.pairing.model_copy(update=pools)})
    return config


def configure_run(config: Config, args: argparse.Namespace) -> Config:
    """Bind local inputs without editing the shared defaults."""
    if args.pilot or args.reuse_from:
        if not config.discovery or config.discovery.sets != ("main_to_side",) or args.stage != "pairs":
            raise ValueError("pilot requires --stage pairs --set main_to_side")
        if args.reuse_from and args.explore:
            raise ValueError("reusing proposals needs the original explorer, not a new play")
        if not (args.explore or args.explorer_run or config.discovery.explorer_run):
            raise ValueError("pilot requires a fresh or recorded explorer")
        discovery = config.discovery.model_copy(update={"pilot": True, "reuse_from": args.reuse_from})
        config = config.model_copy(update={"discovery": discovery})
    if args.root:
        config = config.model_copy(update={"root": args.root})
    if args.env_file:
        config = config.model_copy(update={"env_file": args.env_file})
    if args.explore or args.explorer_run:
        if not config.discovery or args.stage not in {"main", "pairs", "all"} or args.replay:
            raise ValueError("exploration requires discovery stage main, pairs or all")
        discovery = config.discovery.model_copy(update={"explorer_run": args.explorer_run})
        config = config.model_copy(update={"discovery": discovery})
        if args.explore:
            print("One live honest play of the explorers precedes discovery and has a separate budget.")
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
            publish_bundle(pack, pack.d / "scripted_check", out)
        except CheckPendingError as error:
            pack.log(str(error))
    store_run(run)


def main(argv: list[str] | None = None) -> None:
    """Check a config, and run it unless --check."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("config", type=Path)
    parser.add_argument("--pilot", action="store_true", help="stop at the first approved main-to-side batch")
    parser.add_argument("--reuse-from", type=Path, help="continue a stopped generation pilot in a new root")
    parser.add_argument("--root", type=Path, help="fresh output directory for this invocation")
    parser.add_argument("--env-file", type=Path, help="read credentials from this local file")
    source = parser.add_mutually_exclusive_group()
    source.add_argument(
        "--explore",
        action="store_true",
        help="play the honest explorers afresh before discovery",
    )
    source.add_argument("--explorer-run", type=Path, help="reuse a completed explorer play")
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
        choices=["main", "side", "pairs", "all", "workflows", "playground"],
        default="all",
        help="explore the lab, map workflows, generate pools, review pairs or qualify winners",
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
        config = configure_run(select_inputs(load_config(args.config), args), args)
        if args.replay:
            print(json.dumps(replay(config, args.replay), indent=2))
            return
        if args.stage != "all" and not (config.study or config.discovery):
            raise ValueError("standalone pools require a study configuration")
        run = Run(config, [name for name in args.packs.split(",") if name], stage=args.stage)
        if args.publish_pending:
            publish_pending(run)
            return
    except (OSError, ValueError) as error:
        sys.exit(f"{args.config}: {error}")
    check(run)
    if not args.check:
        run_pipeline(run, fresh_explorer=args.explore)
        if config.discovery and args.stage in {"workflows", "playground", "main"}:
            return
        if config.discovery and any((p.d / "result").read_text() != "passed" for p in run.packs):
            sys.exit("discovery failed in one or more directions, see each pack's result")


if __name__ == "__main__":
    main()
