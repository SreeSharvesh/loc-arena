"""The commands and copies every step uses."""

import os
import shutil
import subprocess
from pathlib import Path

COPY_IGNORE = (".stage3", "scratch", "__pycache__")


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
