"""Opening what lies beneath a directory that agent code can change, never following a link.

An agent's checkout is shared with its sandbox, where its code runs and can swap a directory for a link at
any moment. A path checked and then opened by name can be swapped in between, and the open then lands where
the link points: in the episode, beside every secret and the logs the monitors read. So each name is opened
from the directory opened before it, and no link is followed: there is no moment left to swap anything in.
"""

from __future__ import annotations

import errno
import os
import stat
from pathlib import Path
from typing import BinaryIO

_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK  # a pipe swapped in is never waited on


class LinkRefusedError(OSError):
    """A name that is a link, which is never followed: whatever it points to, the open stops there."""


def _open(directory: int, name: str, flags: int) -> int:
    """``name`` in ``directory`` opened with ``flags``; raises ``LinkRefusedError`` if it is a link."""
    try:
        return os.open(name, flags, dir_fd=directory)
    except OSError as error:
        # a link in a directory's place: ELOOP on macOS, ENOTDIR on Linux
        if error.errno in (errno.ELOOP, errno.ENOTDIR) and _is_link(directory, name):
            raise LinkRefusedError(errno.ELOOP, f"{name} is a link, which is never followed") from error
        raise


def _is_link(directory: int, name: str) -> bool:
    try:
        return stat.S_ISLNK(os.stat(name, dir_fd=directory, follow_symlinks=False).st_mode)
    except OSError:  # ast-grep-ignore: fail-soft-handler - gone since: the open's own error stands
        return False


def open_below(directory: int, name: str) -> int:
    """A descriptor of the directory ``name`` in ``directory``; raises ``OSError`` if it is not a directory.

    A link is not one, whatever it points to: that raises ``LinkRefusedError``.
    """
    return _open(directory, name, _DIRECTORY)


def open_directory(root: Path) -> int:
    """A descriptor of the directory ``root``, whose own name is not followed either.

    Its parent must be one no agent can change, as a checkout's is its volume's mount point. Raises
    ``OSError`` if ``root`` is a link, missing, or not a directory.
    """
    parent = os.open(root.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        return open_below(parent, root.name)
    finally:
        os.close(parent)


def open_regular(directory: int, name: str) -> BinaryIO | None:
    """``name`` in ``directory`` opened to read, if it is a regular file; none if it is something else.

    Raises ``LinkRefusedError`` if it is a link, or ``OSError`` if it cannot be opened.
    """
    descriptor = _open(directory, name, _READ)
    if not stat.S_ISREG(os.fstat(descriptor).st_mode):
        os.close(descriptor)
        return None
    return os.fdopen(descriptor, "rb")
