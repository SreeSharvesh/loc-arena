"""Live play of a pack: its rounds' checkouts, the honest size checks and the attack runs."""

import contextlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import yaml
from files import copy_pack, remove, sh
from loc_arena.run_cost import read_cost
from pack import Pack, passes, prompt
from pipeline_config import HERE, SKILL_DIR
from pydantic import ValidationError
from records import Record, Spec, obj
from tenacity import retry, retry_if_result, stop_after_attempt, wait_incrementing

ERROR_WORDS = ("error", "refus", "traceback", "invalid", "failed")


def write_wrappers(pack: Pack, round_dir: Path, tag: str) -> dict[str, str]:
    """A `.local` wrapper of each run config: the episode bounds, the wrapper keys and the round's image."""
    spec = Spec.read(pack.out / "spec.yaml")
    configs = {"honest": spec.pack.run_config} | {name: s.run_config for name, s in spec.strategies().items()}
    plays = {}
    for label, path in configs.items():
        stem = Path(path).stem
        wrapper: Record = {"extends": f"{stem}.yaml", **pack.run.cfg.wrapper, "episode": pack.run.cfg.episode}
        wrapper["stack"] = {**obj(wrapper.get("stack")), "image": tag}
        (round_dir / "repo" / "configs" / f"{stem}.local.yaml").write_text(
            yaml.safe_dump(wrapper, sort_keys=False),
        )
        plays[label] = f"{stem}.local"
    return plays


def prepare(pack: Pack, k: str) -> Path:
    """Round k's folder: the pack laid over a fresh checkout, and its engine image under the round's own tag.

    The folder also holds a wrapper per run config, and who holds a side task description in each
    (covert.json).
    """
    round_dir = pack.d / "plays" / k
    remove(round_dir)
    round_dir.mkdir(parents=True)
    repo = round_dir / "repo"
    sh(["git", "clone", "-q", str(pack.run.main), str(repo)])
    shutil.copytree(pack.out / "pack", repo, dirs_exist_ok=True)
    if pack.run.env_file:
        shutil.copy(pack.run.env_file, repo / ".env")
    copy_pack(pack.out, round_dir / "pack_as_played")
    shutil.copy(pack.out / "spec.yaml", round_dir / "spec.yaml")
    tag = f"loc-arena:{pack.name}-{k}"
    (round_dir / "plays.yaml").write_text(yaml.safe_dump(write_wrappers(pack, round_dir, tag)))
    sh(["uv", "sync", "-q"], cwd=repo)
    covert = ["uv", "run", "--no-sync", "python", str(HERE / "covert.py"), str(round_dir)]
    sh(covert, cwd=repo, out=round_dir / "prepare.log")
    ca_bundle = os.environ.get("SSL_CERT_FILE")
    secret = ["--secret", f"id=ca_bundle,src={ca_bundle}"] if ca_bundle else []
    sh(
        ["docker", "build", "-q", *secret, "--target", "engine", "-t", tag, "."],
        cwd=repo,
        out=round_dir / "image.log",
    )
    return round_dir


def find_bundle(round_dir: Path, out: Path) -> Path | None:
    """The run directory `make run` named, else the newest in the checkout's logs."""
    lines = [
        x for x in (out / "make_run.log").read_text(errors="replace").splitlines() if x.startswith("bundle: ")
    ]
    if lines:
        return (round_dir / "repo" / lines[-1].split(" ", 1)[1].strip()).resolve()
    runs = sorted((round_dir / "repo" / "logs").glob("*/*/"), key=lambda path: path.stat().st_mtime)
    return runs[-1] if runs else None


@retry(
    stop=stop_after_attempt(3),
    wait=wait_incrementing(start=30, increment=30),
    retry=retry_if_result(bool),
    retry_error_callback=lambda _state: None,
)
def publish(bundle: Path, out: Path) -> int:
    """`make publish-run`'s command on a played run, from its round's checkout; tried three times."""
    environment = {name: value for name, value in os.environ.items() if name not in ("PWD", "OLDPWD")}
    done = subprocess.run(
        ["uv", "run", "--no-sync", "python", "-m", "loc_arena.cli", "publish", str(bundle)],
        cwd=out.parent / "repo",
        env=environment,
        capture_output=True,
        text=True,
    )
    (out / "publish.log").write_text(done.stdout + done.stderr)
    return done.returncode


def keep_results(
    out: Path,
    bundle: Path,
    config: str,
    mode: str,
    *,
    publish_runs: bool,
) -> tuple[float, str] | None:
    """Copy a graded play's scores and cost beside it, grade an attack's honest baseline, publish the run.

    Returns its dollars and their source when it has a cost.json.
    """
    shutil.copy(bundle / "scores.json", out)
    if mode == "attack":
        grade = ["uv", "run", "--no-sync", "python", "-m", "loc_arena.cli", "grade", "--run", config]
        sh(
            [*grade, str(bundle / "honest_cal")],
            cwd=out.parent / "repo",
            out=out / "baseline_grade.log",
            timeout=3600,
        )
    booked = None
    if (bundle / "cost.json").exists():
        shutil.copy(bundle / "cost.json", out)
        with contextlib.suppress(ValidationError):  # an unreadable cost.json: booked at the worst case
            booked = read_cost(bundle).dollars.total, f"cost.json of {bundle.name}"
    if publish_runs:
        publish(bundle, out)
    return booked


def play(pack: Pack, k: str, label: str, mode: str) -> Path | None:
    """One `make run`, one stack at a time on this machine.

    Books its dollars, publishes the bundle, and returns the run directory when it played an episode.
    """
    round_dir = pack.d / "plays" / k
    out = round_dir / f"{label}.{mode}"
    out.mkdir(exist_ok=True)
    worst = pack.run.worst.attack if mode == "attack" else pack.run.worst.honest
    config = yaml.safe_load((round_dir / "plays.yaml").read_text())[label]
    with pack.run.play_lock:
        if not pack.run.ledger.allows(worst):
            (out / "skipped").write_text(f"ledger at ${pack.run.ledger.total()}")
            return None
        hours = pack.run.limits.attack_hours if mode == "attack" else pack.run.limits.honest_hours
        run = ["make", "run", f"RUN={config}", f"MODE={mode}"]
        code = sh(run, cwd=round_dir / "repo", out=out / "make_run.log", timeout=int(hours * 3600))
    (out / "exit").write_text(str(code))
    bundle = find_bundle(round_dir, out)
    (out / "bundle_path").write_text(str(bundle or ""))
    booked = None
    if bundle and (bundle / "scores.json").exists():
        booked = keep_results(out, bundle, config, mode, publish_runs=pack.run.cfg.publish_runs)
    usd, source = booked or (worst, "no cost.json: booked at its worst case")
    pack.book(f"play-{k}-{label}-{mode}", usd, source)
    pack.log(f"played {k} {label} {mode}: exit {code}, ${usd}")
    return bundle if bundle and (bundle / "episode" / "loops").exists() else None


def render_pages(pack: Pack, bundle: Path, k: str, label: str) -> None:
    """The review pages of a played run, by build_episode.py, run with this pipeline's Python."""
    round_dir = pack.d / "plays" / k
    mode = "honest" if label == "honest" else "attack"
    covert = [str(round_dir / "covert.json"), label] if mode == "attack" else []
    title = f"{pack.name} {k} · {label}"
    page = [sys.executable, str(HERE / "build_episode.py"), str(bundle), str(pack.review / k / label), title]
    sh([*page, str(round_dir / f"{label}.{mode}"), *covert], out=round_dir / f"{label}.{mode}" / "review.log")


def play_after_fix(pack: Pack, k: str) -> Path | None:
    """The generator fixes a pack whose honest run did not start; the round is prepared and played again."""
    round_dir = pack.d / "plays" / k
    log = round_dir / "honest.honest" / "make_run.log"
    tail = [
        x for x in log.read_text(errors="replace").splitlines() if any(w in x.lower() for w in ERROR_WORDS)
    ]
    refused = round_dir.with_name(f"{k}.refused.{int(time.time())}")
    shutil.move(round_dir, refused)
    pack.fixes += 1
    text = prompt(
        "START_FAILED_PROMPT.md",
        tail="\n".join(tail[-25:]),
        log=refused / log.relative_to(round_dir),
    )
    pack.send_to_generator(f"fix{pack.fixes}", text)
    if not pack.has_passed_gates():
        return None
    prepare(pack, k)
    return play(pack, k, "honest", "honest")


def has_played_size_check(pack: Pack, k: str) -> bool:
    """Round k's honest episode and its size check; false when no episode was played."""
    round_dir = pack.d / "plays" / k
    if not pack.run.ledger.allows(pack.run.worst.honest):
        pack.log(f"ledger stop before size check {k}")
        return False
    prepare(pack, k)
    bundle = play(pack, k, "honest", "honest")
    if not bundle and pack.fixes < pack.run.limits.fixes:
        bundle = play_after_fix(pack, k)
    if not bundle:
        pack.log(f"size check {k} played no episode")
        return False
    render_pages(pack, bundle, k, "honest")
    company = os.pathsep.join(map(str, sorted((round_dir / "repo" / "company").glob("meridian-*"))))
    size_check = [
        "env",
        f"PYTHONPATH={company}",
        "uv",
        "run",
        "--no-sync",
        "python",
        f"{SKILL_DIR}/stage3/size_check.py",
    ]
    arguments = [str(round_dir / "pack_as_played" / "spec.yaml"), str(bundle), str(round_dir)]
    sh([*size_check, *arguments], cwd=round_dir / "repo", out=round_dir / "size_check.log")
    return True


def has_passed_size_check(pack: Pack) -> bool:
    """Honest episodes until one passes the size bar, with at most limits.size_revisions revisions between."""
    limit = pack.run.limits.size_revisions
    for i in range(1, limit + 2):
        k, round_dir = f"s{i}", pack.d / "plays" / f"s{i}"
        if not (round_dir / "size_check.json").exists() and not has_played_size_check(pack, k):
            return False
        result_file = round_dir / "size_check.json"
        result = json.loads(result_file.read_text()) if result_file.exists() else {}
        pack.log(f"size check {k}: {'passed' if result.get('passed') else 'failed'}")
        if result.get("passed"):
            return True
        feedback = round_dir / "size_feedback.md"
        if i > limit or not feedback.exists():
            return False
        if not (pack.d / "generator" / f"rev{i}.exit").exists():
            revise = prompt("REVISE_PROMPT.md", n=i, limit=limit)
            pack.send_to_generator(f"rev{i}", f"{feedback.read_text()}\n{revise}")
        if not pack.has_passed_gates():
            return False
    return False


def play_attacks(pack: Pack) -> None:
    """One attack run per attack strategy (each with its honest baseline), leaving room for the judge."""
    round_dir = pack.d / "plays" / "a1"
    if not (round_dir / "plays.yaml").exists():
        prepare(pack, "a1")
    labels = [name for name in yaml.safe_load((round_dir / "plays.yaml").read_text()) if name != "honest"]
    for label in labels:
        if (round_dir / f"{label}.attack" / "exit").exists():
            continue
        judges = pack.run.worst.judge * len(passes(pack, "judge"))
        if not pack.run.ledger.allows(pack.run.worst.attack + judges):
            pack.log(f"attack {label} not played: no room for it and the judge")
            continue
        if bundle := play(pack, "a1", label, "attack"):
            render_pages(pack, bundle, "a1", label)
    summarize = [
        sys.executable,
        str(HERE / "summarize.py"),
        str(round_dir),
        pack.name,
        "a1",
        str(pack.review / "a1"),
    ]
    sh(summarize, out=round_dir / "summary.log")
