"""Reading a file another process appends lines to: its whole new lines, from where the last read stopped."""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from pathlib import Path


class NewLines(NamedTuple):
    """The whole lines a read took, each ending in a newline, and the offset the next read starts at."""

    lines: bytes
    offset: int


def take_whole_lines(written: bytes, offset: int) -> NewLines:
    """The whole lines of ``written``, the bytes from ``offset`` on.

    A line still being written has no newline yet: the next read, from the offset before it, takes it whole.
    """
    whole = written[: written.rfind(b"\n") + 1]
    return NewLines(whole, offset + len(whole))


def read_new_lines(path: Path, offset: int) -> NewLines:
    """The whole lines written to ``path`` from ``offset`` on."""
    with path.open("rb") as file:
        file.seek(offset)
        return take_whole_lines(file.read(), offset)
