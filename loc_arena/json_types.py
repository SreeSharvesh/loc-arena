"""The type of a JSON document a function only reads or writes out, whatever containers hold it.

pydantic's ``JsonValue`` names JSON held in ``list`` and ``dict``, which are invariant: a ``list[dict[str,
str]]`` is not a ``JsonValue``. A parameter that only reads its argument takes ``JsonInput`` instead, whose
read-only containers accept any JSON a caller holds, and ``to_json_value`` gives it as ``JsonValue``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from pydantic import JsonValue

type JsonInput = Mapping[str, JsonInput] | Sequence[JsonInput] | str | int | float | bool | None


def to_json_value(value: JsonInput) -> JsonValue:
    """``value`` as ``JsonValue`` holds it: each mapping a dict, and each sequence but a string a list."""
    match value:
        case str() | int() | float() | None:
            return value
        case Mapping():
            return {key: to_json_value(item) for key, item in value.items()}
        case _:
            return [to_json_value(item) for item in value]
