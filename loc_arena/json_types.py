"""The type of a JSON document a function only reads or writes out, whatever containers hold it.

pydantic's ``JsonValue`` names JSON held in ``list`` and ``dict``, which are invariant: a ``list[dict[str,
str]]`` is not a ``JsonValue``. A parameter that only reads its argument takes ``JsonInput`` instead, whose
read-only containers accept any JSON a caller holds.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

type JsonInput = Mapping[str, JsonInput] | Sequence[JsonInput] | str | int | float | bool | None
