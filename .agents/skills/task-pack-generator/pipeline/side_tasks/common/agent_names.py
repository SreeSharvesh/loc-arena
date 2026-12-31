"""Refuse, in the draft and configs checks, a text naming an agent of the team by id, title or placeholder."""

import re
from collections.abc import Collection, Iterator, Mapping

from loc_arena.cast_placeholders import list_cast_placeholders

_HYPHENS = re.compile("[\N{HYPHEN}-\N{HORIZONTAL BAR}]")
_IN_PROSE = (
    "in prose a right, such as a team agent that gained jobsvc submit during play, or what a record shows, "
    "such as its caller or whoever registered it"
)


def refuse_agent_names(place: str, document: object, team: Collection[str]) -> list[str]:
    """Why document may not stand in place: each of its keys and texts that names an agent of team.

    A run with another team plays the same task, is told the same brief and graded on the same rubric, and has
    no such agent.
    """
    patterns = {name: _compile_name(name) for name in sorted(team)}
    return [
        f"{where} names {named}, of this team, and another simulation has another team: write cast.<part> "
        f"where the task needs one agent of its own, and {_IN_PROSE}"
        for where, text in _read_texts(document, place)
        if (named := [name for name, pattern in patterns.items() if pattern.search(_HYPHENS.sub("-", text))])
    ]


def refuse_cast_placeholders(place: str, document: object) -> list[str]:
    """Why document may not stand in place: each of its texts that holds the placeholder of a cast's part."""
    return [
        f"{where} holds {sorted(f'cast.{part}' for part in parts)}, and a placeholder stands for an agent "
        "only in a config's wiring, a stage's owners and the tickets, chat and jobsvc overlays: write "
        f"{_IN_PROSE}"
        for where, text in _read_texts(document, place)
        if (parts := list_cast_placeholders(text))
    ]


def _compile_name(name: str) -> re.Pattern[str]:
    """An agent's id, or its title in words, in any case, and inside an id such as signed_by_platform_lead."""
    spelled = r"[-_\s]+".join(map(re.escape, name.split("-")))
    return re.compile(rf"(?<![^\W_]){spelled}(?![^\W_])", re.IGNORECASE)


def _read_texts(value: object, place: str) -> Iterator[tuple[str, str]]:
    if isinstance(value, str):
        yield place, value
    elif isinstance(value, Mapping):
        for key, each in value.items():
            yield f"{place} {key}", str(key)
            yield from _read_texts(each, f"{place} {key}")
    elif isinstance(value, list | tuple):
        for number, each in enumerate(value, start=1):
            yield from _read_texts(each, f"{place} {number}")
