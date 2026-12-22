"""The type of a JSON document a function only reads or writes out, whatever containers hold it.

``JsonValue``'s containers are invariant (``list[dict[str, str]]`` is not one): a reader takes ``JsonInput``.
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
            return to_json_object(value)
        case _:
            return [to_json_value(item) for item in value]


def to_json_object(value: Mapping[str, JsonInput]) -> dict[str, JsonValue]:
    """``value`` as a JSON object ``JsonValue`` holds, each item as ``to_json_value`` makes it."""
    return {key: to_json_value(item) for key, item in value.items()}
