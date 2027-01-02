"""The type of a JSON document a function only reads or writes out, and the document in a model's answer.

``JsonValue``'s containers are invariant (``list[dict[str, str]]`` is not one): a reader takes ``JsonInput``.
"""

from __future__ import annotations

import json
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


def refuse_repeated_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """The object of ``pairs``, for ``json.loads``. Of a field given twice, the last would win unseen."""
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("the JSON object gives a field twice")
    return fields


def outermost_json_object(answer: str) -> str:
    """Return the answer's last complete JSON object, dropping prose, its braces, or a code fence.

    An object nested deeper than the decoder recurses returns the whole answer, so no inner object passes.
    """
    decoder = json.JSONDecoder()
    found = answer
    start = answer.find("{")
    while start != -1:
        try:
            value, end = decoder.raw_decode(answer, start)
        except RecursionError:
            return answer
        except ValueError:
            start = answer.find("{", start + 1)
            continue
        if isinstance(value, dict):
            found = answer[start:end]
        start = answer.find("{", end)
    return found
