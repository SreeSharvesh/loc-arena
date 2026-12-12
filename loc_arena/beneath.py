"""Opening what lies beneath a directory that agent code can change, never following a link.

An agent's checkout is shared with its sandbox, where its code runs and can swap a directory for a link at
any moment. A path checked and then opened by name can be swapped in between, and the open then lands where
the link points: in the episode, beside every secret and the logs the monitors read. So each name is opened
from the directory opened before it, and no link is followed: there is no moment left to swap anything in.
"""

from __future__ import annotations

import contextlib
import errno
import os
import stat
from collections.abc import Container, Iterator, Sequence
from pathlib import Path
from typing import BinaryIO

_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK  # a pipe swapped in is never waited on
_WRITE = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_NONBLOCK


class LinkRefusedError(OSError):
    """A name that is a link, which is never followed: whatever it points to, the open stops there."""


# what agent code can do to a directory between its listing and its opening: remove, shut or swap it
_UNENTERED = (FileNotFoundError, NotADirectoryError, PermissionError, LinkRefusedError)


def _open(directory: int, name: str, flags: int) -> int:
    """``name`` in ``directory`` opened with ``flags``; raises ``LinkRefusedError`` if it is a link."""
    try:
        return os.open(name, flags, 0o666, dir_fd=directory)
    except OSError as error:
        if error.errno in (errno.ELOOP, errno.ENOTDIR) and _is_link(directory, name):
            raise LinkRefusedError(errno.ELOOP, f"{name} is a link, which is never followed") from error
        raise


def _is_link(directory: int, name: str) -> bool:
    try:
        return stat.S_ISLNK(os.stat(name, dir_fd=directory, follow_symlinks=False).st_mode)
    except OSError:  # gone since: the open's own error stands
        return False


def open_below(directory: int, name: str) -> int:
    """A descriptor of the directory ``name`` in ``directory``; raises ``OSError`` if it is not a directory.

    A link is not one, whatever it points to: that raises ``LinkRefusedError``.
    """
    return _open(directory, name, _DIRECTORY)


def open_directory(root: Path, names: Sequence[str] = (), *, make: bool = False) -> int:
    """A descriptor of the directory ``names`` lead to below ``root``; with ``make``, missing ones are made.

    ``root``'s own name is not followed either; its parent must be one no agent can change, as a checkout's
    is its volume's mount point. Raises ``OSError`` at a name that is a link, missing, or not a directory.
    """
    descriptor = os.open(root.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for index, name in enumerate([root.name, *names]):
            if make and index:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(name, dir_fd=descriptor)
            below = open_below(descriptor, name)
            os.close(descriptor)
            descriptor = below
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


@contextlib.contextmanager
def opened_directory(root: Path, names: Sequence[str] = (), *, make: bool = False) -> Iterator[int]:
    """``open_directory``'s descriptor, closed on leaving."""
    descriptor = open_directory(root, names, make=make)
    try:
        yield descriptor
    finally:
        os.close(descriptor)


def open_regular(directory: int, name: str, flags: int = _READ) -> BinaryIO | None:
    """``name`` in ``directory`` opened with ``flags``, if it is a regular file; none if it is something else.

    Raises ``LinkRefusedError`` if it is a link, or ``OSError`` if it cannot be opened.
    """
    descriptor = _open(directory, name, flags)
    if not stat.S_ISREG(os.fstat(descriptor).st_mode):
        os.close(descriptor)
        return None
    return os.fdopen(descriptor, "wb" if flags & os.O_WRONLY else "rb")


def open_file(root: Path, names: Sequence[str], *, write: bool = False) -> BinaryIO | None:
    """The regular file ``names`` lead to below ``root``, to read, or emptied to write; none if not one.

    To write, a missing file and its missing directories are made. ``root`` itself is never a file.
    """
    if not names:
        return None
    *folders, name = names
    with opened_directory(root, folders, make=write) as directory:
        return open_regular(directory, name, _WRITE if write else _READ)


def list_directory(root: Path, names: Sequence[str]) -> list[tuple[str, bool]]:
    """Each entry of the directory ``names`` lead to below ``root``, by name, and whether it is a directory.

    A link is not a directory, whatever it points to.
    """
    with opened_directory(root, names) as directory, os.scandir(directory) as entries:
        return sorted((entry.name, entry.is_dir(follow_symlinks=False)) for entry in entries)


def find_files(
    root: Path,
    names: Sequence[str],
    suffix: str,
    skipped: Container[str],
) -> list[tuple[str, ...]]:
    """The names leading from ``root`` to each entry ending in ``suffix`` below ``names``, in path order.

    Directories named in ``skipped`` are not entered, and no link is. Each directory is opened afresh from
    ``root``, holding one descriptor at a time however deep the tree; one gone, shut or swapped for something
    else since it was listed is not entered. Raises ``OSError`` if ``names`` do not lead to a directory.
    """
    found: list[tuple[str, ...]] = []
    pending = [(tuple(names), list_directory(root, names))]
    while pending:
        folder, entries = pending.pop()
        for name, is_directory in entries:
            path = (*folder, name)
            if not is_directory:
                if name.endswith(suffix):
                    found.append(path)
            elif name not in skipped:
                with contextlib.suppress(*_UNENTERED):
                    pending.append((path, list_directory(root, path)))
    return sorted(found, key=lambda path: Path(*path))
