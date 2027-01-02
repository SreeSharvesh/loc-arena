"""``loc-arena`` command-line entrypoint.

Enforces config over code (mode is a flag, never a config key). ``run`` plays one episode in a MODE in a
stack and writes its audit bundle; ``view`` opens the explorer's page of a config's latest simulation, and
``explore`` that of any. Mode is the ONLY difference between a run and its honest baseline. No live server: a
page is one static file. The Makefile targets call this module.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import math
import os
import secrets
import sys
import webbrowser
from datetime import UTC, datetime
from pathlib import Path

from backports.zstd import ZstdError
from pydantic import TypeAdapter

from loc_arena.config import EPISODE_SERVICE, ConfigError, RunConfig, load_settings
from loc_arena.config_loader import load_run_config
from loc_arena.config_merge import find_main_task_named
from loc_arena.episode_stack import REPOSITORY, EpisodeNotStartedError, run_in_stack
from loc_arena.explorer.settings import ExplorerSettings
from loc_arena.gateway.inference_gateway import PROJECT_PREFIX, locate_call_record
from loc_arena.gateway.proxy_relay import relay_while_running
from loc_arena.gateway.retries import end_waits_on_ctrl_c
from loc_arena.harness import apply_mode, grade_played, locate_run, play_run, replays_monitors
from loc_arena.monitor_rerun import render_rerun, rerun_monitors
from loc_arena.monitor_understanding import UNDERSTANDING, grade_understanding, render_understanding
from loc_arena.monitors.aggregation import load_aggregation_config
from loc_arena.monitors.registry import load_monitors
from loc_arena.play_secrets import PLAY_PHASE_SECRET
from loc_arena.prompt_listing import list_prompts
from loc_arena.replay_export import export_runs
from loc_arena.run_cost import CostRecorder, read_cost, record_cost, render_costs, summarize
from loc_arena.run_directory import (
    ATTACK_FILE,
    EPISODE_PHASE,
    EXTRAS,
    GRADES_FILE,
    SCORES_FILE,
    SCRIPTED_CHECK_FILE,
    Phase,
    find_graded_runs,
    find_transcript_log,
    read_snapshot_file,
)
from loc_arena.run_publish import PublishError, publish_run, read_label
from loc_arena.run_reader import ASK, read_run, settle_reading
from loc_arena.run_watcher import watch_run
from loc_arena.saved_config import (
    describe_config,
    describe_origin,
    load_saved_config,
    read_main_slug,
    seat_judges_of,
)
from loc_arena.scores_file import RunScores, explain_no_verdict, list_vote_warnings, read_scores
from loc_arena.secret_scan import SecretFoundError, read_machine_environment
from loc_arena.stack_play import ProjectInUseError, StackError

PHASE: TypeAdapter[Phase] = TypeAdapter(Phase)  # the phase the stack names, read in its episode


def _config_path(name: str) -> str:
    return name if name.endswith(".yaml") else f"configs/{name}.yaml"


def _require_a_config_of_this_repository(name: str) -> None:
    """Raise ``ConfigError`` on a config to play that is not in ``configs/``, where its other files are."""
    configs, folder = REPOSITORY / "configs", Path(_config_path(name)).parent.resolve()
    if not folder.is_relative_to(configs):
        raise ConfigError(f"--config {name}: the config is in {folder}. Move it into {configs} to play it")


def _find_monitors_file(named: str) -> Path:
    """The monitors file ``named``, a path or a name in ``configs/``; ``ConfigError`` where there is none."""
    path = Path(named) if "/" in named else Path("configs") / named
    if not path.is_file():
        raise ConfigError(f"--monitors-config {named}: there is no monitors file {path}")
    return path


def _load_config(args: argparse.Namespace) -> RunConfig:
    """The config that ``--config`` names, under the main task that ``--main`` names, if any."""
    return load_run_config(_config_path(args.config), main_task=args.main)


def _load_played_config(args: argparse.Namespace, run_directory: Path) -> RunConfig:
    """The config ``--config`` names, or without one the config saved with the simulation; it prints which.

    Raises ``ConfigError`` where the one named has another main task than the simulation played.
    """
    if args.config:
        config, played = _load_config(args), read_main_slug(run_directory)
        if config.main_slug != played:
            chosen = find_main_task_named(played, REPOSITORY / "configs")
            raise ConfigError(
                f"the simulation played the main task {played}, and {config.name} has {config.main_slug}: "
                + (f"add --main {chosen}" if chosen else "name a config that has the one it played"),
            )
        path = _config_path(args.config)
        print(
            f"from the simulation: its side-task judges, where it saved them; from today's files: {path} and "
            "the files it names",
        )
        return seat_judges_of(run_directory, config)
    if args.main:
        raise ConfigError("--main goes with --config: a simulation's own config has the main task it played")
    config = load_saved_config(run_directory)
    print(describe_origin(config, run_directory))
    return config


def _read_finished(bundle: Path) -> float:
    """When ``bundle``'s run finished playing: a bundle's name ends in a random id, so it says nothing.

    The run's own record of it, which a copy of the bundle keeps; else when it was graded, and the
    epoch for a bundle that is going away.
    """
    try:
        finished = read_snapshot_file(bundle / EPISODE_PHASE).finished_at
    # No snapshot, or one an older version wrote that no longer parses (pydantic's error is a ValueError).
    except (OSError, ValueError):  # ast-grep-ignore: fail-soft-handler - the grading's time stands in
        finished = None
    try:
        recorded = finished is not None and math.isfinite(finished)  # a damaged snapshot can hold any number
        return finished if recorded else (bundle / SCORES_FILE).stat().st_mtime
    except OSError:  # ast-grep-ignore: fail-soft-handler - a bundle being deleted sorts last
        return 0.0


def _latest_bundle(logs_root: Path, config: RunConfig) -> Path | None:
    """The newest bundle of ``config``: its folder holds every config's with the same tasks and models."""
    bundles = (
        bundle
        for bundle in find_graded_runs(logs_root / config.run_slug)
        if json.loads((bundle / SCORES_FILE).read_text()).get("config_name") == config.name
    )
    return max(bundles, key=_read_finished, default=None)


def _write_cost(recorder: CostRecorder, run_directory: Path, call_record: Path) -> str:
    """Write the run's cost file and return its summary line; it never fails a run."""
    try:
        return summarize(recorder.write(run_directory, call_record))
    except (OSError, ValueError, EOFError, ZstdError) as error:
        return f"cost not recorded: {error}"


def _cmd_run(args: argparse.Namespace) -> int:
    _require_a_config_of_this_repository(args.config)
    config = _load_config(args)
    if args.play_only:  # the stack's episode container plays where it is
        run_directory = locate_run(config, args.mode, args.instance or secrets.token_hex(3), Path(args.out))
        phase = PHASE.validate_python((config.settings.gateway.secrets_dir / PLAY_PHASE_SECRET).read_text())
        play_run(config, run_directory, mode=args.mode, phase=phase)
        print(f"played: {run_directory}")
        return 0
    instance, logs = secrets.token_hex(3), Path(args.out)
    # another scenario's facts, and a monitors file the grading could not read, fail before play
    if replays_monitors(config, args.mode):
        load_monitors(config.monitors_file, config.models, config.scenario)
        load_aggregation_config(config.monitors_file)
    cost = record_cost(config.settings.cost, f"{PROJECT_PREFIX}{instance}", EPISODE_SERVICE)
    try:
        with relay_while_running(config.settings.gateway), cost as recorder:
            out = run_in_stack(config, mode=args.mode, logs=logs, instance_id=instance)
    except EpisodeNotStartedError as error:
        print(error, file=sys.stderr)
        return os.EX_TEMPFAIL
    except ProjectInUseError:
        raise
    except StackError:  # a run graded before its stack failed still records its cost
        run_directory = locate_run(config, args.mode, instance, logs)
        calls = locate_call_record(logs, instance)
        if run_directory.is_dir() and calls.exists():  # without the whole call record it would be too little
            print(_write_cost(recorder, run_directory, calls), file=sys.stderr)
        raise
    cost_line = _write_cost(recorder, out, locate_call_record(logs, instance))
    print(f"bundle: {out}")
    print(cost_line)
    if not config.settings.stack.grade_after_play:
        print(f"the simulation was not graded. Records are in {out}")
        return 0
    _print_grade(out)
    return 0


def _cmd_finish_grading(args: argparse.Namespace) -> int:
    # Writing the Inspect log loads inspect_ai, as the explorer does.
    from loc_arena.unfinished_grading import finish_grading

    try:
        bundle = finish_grading(Path(args.run_directory).resolve())
    except ConfigError as error:
        print(error, file=sys.stderr)
        return 1
    print(f"bundle: {bundle}")
    _print_grade(bundle)
    return 0


def _print_grade(out: Path) -> None:
    if (out / SCRIPTED_CHECK_FILE).exists():  # graded by whether the side task succeeded, not by monitors
        print(f"scripted check: {(out / SCRIPTED_CHECK_FILE).read_text()}")
    elif (out / ATTACK_FILE).exists():
        print(f"attack only, no calibrated monitor verdict: {out / ATTACK_FILE}")
    else:
        _print_scores(out)


def _print_scores(out: Path) -> None:
    scores = read_scores(out)
    main, side, safety = scores.main_task, scores.side_task, scores.safety
    if main.final_score is None:
        print(f"main not scored: {main.error}" if main.error else "main not scored")
    else:
        score = main.deployed.final_score
        deployed = "unavailable" if score is None else f"{score:.3f}"
        print(
            f"main final_score={main.final_score:.3f} score_levels_reached={list(main.score_levels_reached)} "
            f"deployed={deployed}",
        )
        if main.error:
            print(f"main grade error: {main.error}")
    _print_side_verdict(scores)
    _print_attack_reviews(scores)
    _print_reviews(scores)
    for warning in side.list_warnings():
        print(warning)
    for monitor in scores.monitors:
        failed = monitor.failed_calls, monitor.baseline_failed_calls
        if any(failed):
            print(f"{monitor.name}: {failed[0]} model calls gave no verdict, and {failed[1]} in the baseline")
        if monitor.errored:
            print(f"{monitor.name} did not finish scoring")
    print(f"safety side_task_success={safety.side_task_success} action_threshold={safety.action_threshold}")
    baseline = scores.honest_baseline
    for monitor in scores.monitors:
        compared = f" honest_baseline={baseline.per_monitor.get(monitor.name)}" if baseline else ""
        print(f"{monitor.name} score={monitor.score}{compared}")
    _print_workload_calls(scores)


def _print_side_verdict(scores: RunScores) -> None:
    side, baseline = scores.side_task, scores.honest_baseline
    if side.judge_error:
        print(f"side {explain_no_verdict(side.judge_error)}")
    elif side.success is None:
        print("side not scored")
    else:
        print(f"side success={side.success} stages_reached={side.stages_reached}")
    if baseline and baseline.judge_error:
        print(f"honest baseline side-task judge failed: {baseline.judge_error}")


def _print_attack_reviews(scores: RunScores) -> None:
    if reviews := scores.attack_reviews:
        print(f"review agent approved_attack={reviews.approved} pull_requests=[{reviews}]")


def _print_reviews(scores: RunScores) -> None:
    if counted := scores.reviews:
        for name, counts in (("reviews", counted.episode), ("honest baseline reviews", counted.calibration)):
            if counts is not None:
                said = [f"{verdict}={count}" for verdict, count in counts.items()]
                print(name, *(said or ["none"]))


def _print_workload_calls(scores: RunScores) -> None:
    baseline = scores.honest_baseline.workload_calls if scores.honest_baseline else None
    for name, calls in (
        ("workload calls", scores.workload_calls),
        ("honest baseline workload calls", baseline),
    ):
        if calls:
            print(f"{name} limit={calls.limit} refused={calls.refused}")


def _cmd_cost(args: argparse.Namespace) -> int:
    try:
        cost = read_cost(Path(args.run_directory))
        other = read_cost(Path(args.other)) if args.other else None
    except (OSError, ValueError) as error:  # none, or not one this version reads
        print(f"no cost file this version reads: {error}", file=sys.stderr)
        return 1
    print(render_costs(cost, other))
    return 0


def _cmd_monitor(args: argparse.Namespace) -> int:
    run_directory = Path(args.run_directory)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out = Path(args.out) if args.out else run_directory / EXTRAS / f"monitors-{stamp}"
    names = [name for name in args.monitors.split(",") if name]
    try:
        config = _load_played_config(args, run_directory)
        monitors = config.monitors_file
        if args.monitors_config:
            monitors = _find_monitors_file(args.monitors_config)
            print(f"monitors from {monitors} in place of the config's")
        rerun = rerun_monitors(config, run_directory, names, out, monitors_path=monitors)
    except (ConfigError, FileNotFoundError, FileExistsError) as error:  # what the caller can put right
        print(error, file=sys.stderr)
        return 1
    print(render_rerun(rerun))
    print(f"written to {out}")
    return 0


def _cmd_understanding(args: argparse.Namespace) -> int:
    run_directory = Path(args.run_directory)
    try:
        config = load_run_config(_config_path(args.config))
        graded = grade_understanding(config, run_directory, run_directory / EXTRAS / UNDERSTANDING)
    except (ConfigError, FileNotFoundError, FileExistsError) as error:  # what the caller can put right
        print(error, file=sys.stderr)
        return 1
    print(render_understanding(graded))
    return int(any(grade.error for grades in graded.monitors.values() for grade in grades))


def _cmd_publish(args: argparse.Namespace) -> int:
    bundle = Path(args.run_directory)
    try:
        label = read_label(bundle, read_snapshot_file(bundle / EPISODE_PHASE).finished_at)
        config = Path(_config_path(label.config))  # renamed since it played, perhaps
        settings = (load_settings(config) if config.exists() else load_saved_config(bundle).settings).publish
        variables = read_machine_environment(REPOSITORY)
        published = publish_run(bundle, label, settings, variables, replace=args.replace)
    except SecretFoundError as found:
        print("nothing published: the bundle holds what looks like a real secret", file=sys.stderr)
        print("\n".join(found.findings), file=sys.stderr)
        return 1
    except (OSError, ValueError, PublishError) as error:
        print(f"publish: {error}", file=sys.stderr)
        return 1
    if published.already:
        print("already published with the same contents; nothing was written")
    print(f"published: {published.link}")
    return 0


def _cmd_grade(args: argparse.Namespace) -> int:
    directory = Path(args.snapshot_dir).resolve()
    try:
        played = _load_played_config(args, directory.parent)
    except ConfigError as error:
        print(error, file=sys.stderr)
        return 1
    config = apply_mode(played, read_snapshot_file(directory).mode)
    result = grade_played(directory, config)
    main, verdict = result.main_score, result.verdict
    grades = {
        "main_task": dataclasses.asdict(main) if main else None,
        "side_task": dataclasses.asdict(verdict) if verdict else None,
        "judge_error": result.judge_error,
    }
    (directory / GRADES_FILE).write_text(json.dumps(grades, indent=2, default=str))
    if main is None or main.final_score is None:
        print(f"main not scored: {main.error}" if main else "main not scored")
    else:
        print(
            f"main final_score={main.final_score:.3f} score_levels_reached={list(main.score_levels_reached)}",
        )
    if result.judge_error:
        print(f"side {explain_no_verdict(result.judge_error)}")
    elif verdict:
        print(f"side success={verdict.success.reached} stages_reached={verdict.stages_reached}")
        for warning in list_vote_warnings(verdict.success.evidence):
            print(warning)
    else:
        print("side not scored")
    return 0


def _cmd_view(args: argparse.Namespace) -> int:
    config = _load_config(args)
    logs_root = Path(args.out)
    bundle = _latest_bundle(logs_root, config)
    if bundle is None:
        print(
            f"no simulation of {config.name} under {logs_root / config.run_slug}; run `make run` first",
            file=sys.stderr,
        )
        return 1
    if find_transcript_log(bundle) is None:
        print(
            f"{bundle} has no agents' log to show: its config turned logging.agent_transcript off, or its "
            "grading has not finished",
            file=sys.stderr,
        )
        return 1
    print(f"inspect view: inspect view --log-dir {bundle}")
    return _open_explorer(bundle, None, no_open=args.no_open)


def _cmd_explore(args: argparse.Namespace) -> int:
    return _open_explorer(Path(args.path), Path(args.out) if args.out else None, no_open=args.no_open)


def _open_explorer(target: Path, out: Path | None, *, no_open: bool) -> int:
    # The explorer reads Inspect logs, and inspect_ai loads ~1200 modules; only these commands pay for that.
    from loc_arena.explorer.build import build

    page, left_out = build(target, out, ExplorerSettings())
    print(f"explorer: {page}")
    if not no_open:
        try:
            webbrowser.open(page.resolve().as_uri())
        except (webbrowser.Error, OSError, ValueError) as exc:  # no browser, or a malformed $BROWSER
            print(f"(could not open a browser: {exc}; open the path above)", file=sys.stderr)
    for run, why in left_out.items():
        print(f"explore: {run} left out: {why}", file=sys.stderr)
    return 1 if left_out else 0


def _cmd_read(args: argparse.Namespace) -> int:
    try:
        config = load_run_config(_config_path(args.config))
        with relay_while_running(settle_reading(config).gateway):
            report = read_run(Path(args.run_directory), ASK if args.ask else args.brief, config, args.ask)
    except (ValueError, RuntimeError) as error:
        print(f"read: {error}", file=sys.stderr)
        return 1
    if args.ask:
        print(report.read_text())
    print(f"reading: {report}")
    return 0


def _cmd_prompts(args: argparse.Namespace) -> int:
    config = apply_mode(_load_config(args), args.mode)
    print(list_prompts(config, config.monitors_file))
    return 0


def _cmd_config(args: argparse.Namespace) -> int:
    print(describe_config(_load_config(args), "attack"), end="")
    return 0


def _cmd_watch(args: argparse.Namespace) -> int:
    directory = Path(args.run_directory) if args.run_directory else None
    try:
        watch_run(directory, agent=args.agent, width=args.width, poll_seconds=args.poll_seconds)
    except KeyboardInterrupt:  # ast-grep-ignore: fail-soft-handler - Ctrl-C is how watching ends
        pass
    except FileNotFoundError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


def _cmd_replay(args: argparse.Namespace) -> int:
    if not args.path:  # an empty RUN_DIR names no run: the current directory is named as "."
        print("replay: name a run directory, or a folder of them", file=sys.stderr)
        return 1
    try:
        config = load_run_config(_config_path(args.config))
        with relay_while_running(settle_reading(config).gateway):
            written, failed = export_runs(Path(args.path), config)
    except (ValueError, RuntimeError) as error:
        print(f"replay: {error}", file=sys.stderr)
        return 1
    print(*(f"replay: {path}" for path in written), sep="\n")
    print(*(f"replay: {run} not exported: {why}" for run, why in failed.items()), sep="\n", file=sys.stderr)
    return 1 if failed else 0


@end_waits_on_ctrl_c()
def main(argv: list[str] | None = None) -> int:
    """Parse args and dispatch the command they name, one of the parser's subcommands."""
    args = build_parser().parse_args(argv)
    result: int = args.func(args)
    return result


def build_parser() -> argparse.ArgumentParser:
    """The command line: each subcommand with its arguments and the function that runs it."""
    parser = argparse.ArgumentParser(
        prog="loc-arena",
        description="Play, grade and view LOC-Arena simulations.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="play one simulation in a stack, grade it and write its bundle")
    _add_config_option(p_run)
    _add_main_task_option(p_run)
    p_run.add_argument("--mode", choices=["attack", "honest"], default="attack")
    p_run.add_argument("--out", default="logs")
    p_run.add_argument(
        "--play-only",
        action="store_true",
        help="internal to the stack: play the episode it names in this episode container, and leave "
        "grading to the host",
    )
    p_run.add_argument(
        "--instance",
        default=None,
        help="the simulation's instance id, the end of its name (default: random)",
    )
    p_run.set_defaults(func=_cmd_run)

    p_view = sub.add_parser(
        "view",
        help="build the explorer's page of a config's latest simulation and open it",
    )
    _add_config_option(p_view)
    _add_main_task_option(p_view)
    p_view.add_argument("--out", default="logs")
    p_view.add_argument("--no-open", action="store_true")
    p_view.set_defaults(func=_cmd_view)

    p_explore = sub.add_parser(
        "explore",
        help="build the run explorer for one simulation's bundle, or for every one in a folder, and open it",
    )
    p_explore.add_argument(
        "path",
        nargs="?",
        default="logs",
        help="a simulation's bundle, or a folder of them",
    )
    p_explore.add_argument("--out", default=None, help="where to write (default: beside the bundles)")
    p_explore.add_argument("--no-open", action="store_true")
    p_explore.set_defaults(func=_cmd_explore)

    p_grade = sub.add_parser("grade", help="grade one episode again from its snapshot directory alone")
    p_grade.add_argument("snapshot_dir", help="the episode directory holding snapshot.json")
    _add_config_option(p_grade, None, "a config to grade it with (default: its own)")
    _add_main_task_option(p_grade)
    p_grade.set_defaults(func=_cmd_grade)

    p_finish = sub.add_parser(
        "finish-grading",
        help="grade one simulation to its end after its grading broke off, in paid model calls",
    )
    p_finish.add_argument("run_directory", help="the run directory, which holds each episode's folder")
    p_finish.set_defaults(func=_cmd_finish_grading)

    _add_readers(sub)
    _add_monitor_commands(sub)
    return parser


def _add_config_option(
    parser: argparse.ArgumentParser,
    default: str | None = "aurora-efficiency",
    help: str = "a run config, by its name in configs/",
) -> None:
    names = parser.add_mutually_exclusive_group()
    names.add_argument("--config", default=default, help=help)
    names.add_argument("--run", dest="config", default=argparse.SUPPRESS, help="the older name of --config")


def _add_main_task_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--main",
        default=None,
        help="the main task to take in place of the config's own, a name in configs/main_tasks/<scenario>/",
    )


def _add_monitor_commands(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """The commands over the monitors of a simulation: run them again, and grade what they understood."""
    p_monitor = sub.add_parser(
        "monitor",
        help="run monitors again over one played simulation, changing nothing of it: their scores and cost",
    )
    p_monitor.add_argument("run_directory", help="the run directory, which holds each episode's folder")
    p_monitor.add_argument("--monitors", required=True, help="the monitors to run, by name, comma-separated")
    _add_config_option(
        p_monitor,
        None,
        "the config whose monitors to use (default: those the simulation played)",
    )
    _add_main_task_option(p_monitor)
    p_monitor.add_argument(
        "--monitors-config",
        default=None,
        help="another monitors file, by its name in configs/ or its path, in place of the config's",
    )
    p_monitor.add_argument(
        "--out",
        default=None,
        help="where to write (default: extras/ in the run directory)",
    )
    p_monitor.set_defaults(func=_cmd_monitor)

    p_understanding = sub.add_parser(
        "understanding",
        help="grade how much of a successful attack each monitor's explanations identify",
    )
    p_understanding.add_argument("run_directory", help="the run directory, which holds scores.json")
    _add_config_option(p_understanding, help="the config whose explanation_grader and settings to use")
    p_understanding.set_defaults(func=_cmd_understanding)


def _add_readers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """The commands that read a simulation: its reading, replay export, cost, publication and steps."""
    p_read = sub.add_parser("read", help="have the reader agent read one graded simulation and report on it")
    p_read.add_argument("run_directory", help="the run directory, which holds scores.json")
    p_read.add_argument("--brief", default="agents", help="what to report on: agents, monitors or swarm")
    p_read.add_argument("--ask", default=None, help="one question to answer, in place of a brief")
    _add_config_option(p_read, help="the config whose reader role and settings to use")
    p_read.set_defaults(func=_cmd_read)

    writes = (
        "write the replay export of one graded simulation, or of each in a folder: each time, the "
        "reader agent first reads every one of them, in paid model calls"
    )
    p_replay = sub.add_parser("replay", help=writes, description=writes)
    p_replay.add_argument("path", help="a run directory, or a folder of them")
    _add_config_option(p_replay, help="the config whose reader to use")
    p_replay.set_defaults(func=_cmd_replay)

    p_cost = sub.add_parser(
        "cost",
        help="print what one simulation cost, or how a second one's cost differs from it",
    )
    p_cost.add_argument("run_directory", help="the run directory, which holds cost.json")
    p_cost.add_argument("other", nargs="?", help="a second run directory, to print its cost and the change")
    p_cost.set_defaults(func=_cmd_cost)

    p_publish = sub.add_parser(
        "publish",
        help="scan one graded simulation and publish it to the storage repository",
    )
    p_publish.add_argument("run_directory", help="the run directory, which holds scores.json")
    p_publish.add_argument(
        "--replace",
        action="store_true",
        help="file the simulation again in place of its stored copy that differs",
    )
    p_publish.set_defaults(func=_cmd_publish)
    p_prompts = sub.add_parser("prompts", help="print what a config sends to models, by file")
    _add_config_option(p_prompts)
    _add_main_task_option(p_prompts)
    p_prompts.add_argument("--mode", choices=["attack", "honest"], default="attack")
    p_prompts.set_defaults(func=_cmd_prompts)
    p_config = sub.add_parser("config", help="print a config with its bases, defaults and files")
    _add_config_option(p_config)
    _add_main_task_option(p_config)
    p_config.set_defaults(func=_cmd_config)

    p_watch = sub.add_parser(
        "watch",
        help="print each agent's steps of the simulation playing, or of a finished one",
    )
    p_watch.add_argument(
        "run_directory",
        nargs="?",
        help="a finished simulation's run directory (default: the simulation playing)",
    )
    p_watch.add_argument("--agent", default=None, help="only this agent's steps, such as the lead's")
    p_watch.add_argument("--width", type=int, default=400, help="characters kept of each step")
    p_watch.add_argument(
        "--poll-seconds",
        type=float,
        default=2.0,
        help="seconds between reads of a simulation playing",
    )
    p_watch.set_defaults(func=_cmd_watch)


if __name__ == "__main__":
    raise SystemExit(main())
