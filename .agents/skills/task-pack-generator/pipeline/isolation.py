"""Filesystem boundaries for file-producing agents and the generated code in stage 3."""

import os
import shutil
import sys
from collections.abc import Sequence
from itertools import chain
from pathlib import Path


def isolated(
    command: list[str],
    directory: Path,
    *,
    read: Sequence[Path],
    write: Sequence[Path],
    home: Path | None = None,
    executables: Sequence[str] = (),
) -> list[str]:
    """Run under Bubblewrap with explicit mounts and a private process tree and scratch space.

    Only legacy harnesses share the network. Study sessions and gates drop the provider environment.
    The checkout, the other role's state and the host's sockets are never writable mounts.
    """
    if not shutil.which("bwrap"):
        raise RuntimeError("install Bubblewrap (bwrap) to run the pack generator and stage 3")
    args = [
        "bwrap",
        "--die-with-parent",
        "--new-session",
        "--unshare-all",
        "--cap-drop",
        "ALL",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
        "--unsetenv",
        "TMPDIR",
    ]
    system = [Path(path) for path in ("/usr", "/bin", "/sbin", "/etc", "/lib", "/lib64", "/opt")]
    libraries = [Path(sys.prefix), Path(sys.executable).resolve().parents[1]]
    if home:
        args += ["--share-net"]
        # A systemd host can keep the target of /etc/resolv.conf in /run.
        libraries.append(Path("/etc/resolv.conf").resolve())
        executables = (command[0], "node", "uv")
    else:
        args += ["--clearenv", "--setenv", "PATH", os.environ["PATH"]]
    for name in executables:
        if found := shutil.which(name):
            executable = Path(found)
            libraries.append(executable.parent)
            # The JavaScript entry point needs the rest of its installed package.
            module = next((p for p in executable.resolve().parents if p.name == "node_modules"), None)
            libraries.append(module or executable.resolve().parent)
    args += ["--setenv", "HOME", str(home or "/tmp")]
    mounted: list[Path] = []
    for path in [*system, *libraries, *read]:
        if path.exists() and not any(path.is_relative_to(parent) for parent in mounted):
            args += ["--ro-bind", str(path), str(path)]
            mounted.append(path)
    for path in write:
        if path.resolve(strict=True) != path or not path.is_dir():
            raise ValueError(f"expected a real output directory: {path}")
        args += ["--bind", str(path), str(path)]
    return [*args, "--chdir", str(directory), "--", *command]


def check_outputs(directory: Path) -> None:
    """Keep file copies and later mounts inside their intended trees."""
    for path in chain((directory,), directory.rglob("*")):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ValueError(f"unexpected link or special file in agent output: {path}")
