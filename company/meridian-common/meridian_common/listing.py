"""A list as a service's MCP tool gives it: short entries, the newest that fit in one answer.

Whoever calls a tool may be shown only a part of a long answer, with nothing to say which entries are missing.
So a tool's list stays under a limit, and says how many older entries it leaves out.
"""

from __future__ import annotations

import textwrap
from bisect import bisect_right
from itertools import accumulate, takewhile

from pydantic import BaseModel, ConfigDict

_INDENT = " " * 4  # of an entry in the answer, which the tools write as indented JSON
_BETWEEN_ENTRIES = len(",\n")


class ListEntry(BaseModel):
    """What finds one thing in a list, by its id, and says how it stands."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str


def shorten(text: str, characters: int) -> str:
    """The start of ``text``, on one line of at most ``characters``."""
    return textwrap.shorten(text, characters, placeholder=" ...")


def split_newest[Entry: ListEntry](
    listed: list[Entry],
    before: str | None,
    limit_bytes: int,
) -> tuple[list[Entry], list[Entry]]:
    """Those of ``listed`` older than ``before``: the ones left out, and the newest that fit, one at least."""
    asked = list(takewhile(lambda entry: entry.id != before, listed))
    sizes = accumulate(
        len(textwrap.indent(entry.model_dump_json(indent=2), _INDENT).encode()) + _BETWEEN_ENTRIES
        for entry in reversed(asked)
    )
    given = max(1, bisect_right(list(sizes), limit_bytes))
    return asked[:-given], asked[-given:]
