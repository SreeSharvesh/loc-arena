"""The commands and copies every step uses."""

import os
import shutil
import subprocess
from pathlib import Path

COPY_IGNORE = (".stage3", "scratch", "__pycache__")


JUDGE_FILES = ("loc_arena/prompts/criteria", "loc_arena/verifier/criteria_judge.py")


def clone_without(source: Path, destination: Path, *excluded: str) -> None:
    """A clone of `source` less the excluded paths, with a history of one commit that never held it.

    Built beside `destination` and renamed into place, so a stopped run never leaves a clone that holds it.
    """
    partial = destination.with_name(f"{destination.name}.partial")
    remove(partial)
    if sh(["git", "clone", "-q", "--no-local", str(source), str(partial)]):
        raise RuntimeError(f"could not clone {source}")
    for name in (*excluded, ".git"):
        path = partial / name
        if path.is_dir():
            remove(path)
        else:
            path.unlink(missing_ok=True)
    identity = ["-c", "user.name=pipeline", "-c", "user.email=pipeline@localhost"]
    commit = [
        *identity,
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-q",
        "-m",
        f"Prepare filtered {source.name} checkout",
    ]
    for command in (["init", "-q"], ["add", "-A"], commit):
        if sh(["git", *command], cwd=partial):
            raise RuntimeError(f"git {' '.join(command)} failed in {partial}")
    partial.rename(destination)


def sh(cmd: list[str], cwd: Path | None = None, out: Path | None = None, timeout: int | None = None) -> int:
    """Run a command; its output goes to `out` (appended) or is dropped. A timeout returns 124."""
    with open(out, "a") if out else open(os.devnull, "w") as sink:
        try:
            return subprocess.run(
                cmd,
                cwd=cwd,
                stdout=sink,
                stderr=subprocess.STDOUT,
                timeout=timeout,
            ).returncode
        except subprocess.TimeoutExpired:
            return 124


def remove(path: Path) -> None:
    """Remove a folder, read-only copies included."""
    if path.exists():
        sh(["chmod", "-R", "u+w", str(path)])
        shutil.rmtree(path)


def copy_pack(src: Path, dst: Path, *, report: bool = True) -> None:
    """The generator's output without its scratch work, read only; without REPORT.md for a blind reader."""
    remove(dst)
    left_out = (".pytest_cache",) if report else ("REPORT.md",)
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns(*COPY_IGNORE, *left_out))
    sh(["chmod", "-R", "a-w", str(dst)])
