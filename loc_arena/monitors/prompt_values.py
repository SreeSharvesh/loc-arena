"""A monitor's prompt: the engine's template, the scenario's facts filled, ``$inputs`` left for each event.

A monitor prompt in ``loc_arena/prompts/`` is true of any scenario: each fact of one scenario in it, such as
the company's name or its repositories, is a ``$placeholder``. ``monitors.yaml``'s ``prompt_values`` maps each
one to the scenario prompt file that holds its value, and the loader fills them once. ``$inputs`` stays a
placeholder, which each event's declared inputs fill when the prompt is rendered. See
docs/run-config.md#prompts.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from re import Match
from string import Template
from typing import Final

from scenarios.loader import PROMPTS_DIRECTORY, SCENARIOS_ROOT, parse_prompt, read_pack

from loc_arena.config import ConfigError

PROMPT_INPUTS: Final = "inputs"  # the placeholder, $inputs, where a monitor prompt takes its declared inputs
PROMPT_INPUTS_PLACEHOLDER: Final = f"${PROMPT_INPUTS}"

type PromptReader = Callable[[str], str]  # a prompt file's text, by its path


def read_prompt_file(source: str) -> str:
    """The text of the prompt file ``source``, from the working directory."""
    return Path(source).read_text(encoding="utf-8")


def read_prompt_values(
    declared: object,
    scenario: str | None,
    read: PromptReader,
) -> dict[str, tuple[str, str]]:
    """Each placeholder's value and the file it came from, from ``monitors.yaml``'s ``prompt_values``.

    Raises ``ConfigError`` on a mapping that is not placeholder to file, on a file not named
    ``monitor.<fact>.md`` (``-`` for ``_``), on one outside ``scenario``'s prompts when a run names its
    scenario, since a run's facts are its own, and on one that cannot be read or is empty.
    """
    if declared is None:
        return {}
    if not isinstance(declared, dict) or not all(isinstance(path, str) for path in declared.values()):
        raise ConfigError(f"prompt_values must map each placeholder to its value's file, got {declared!r}")
    values: dict[str, tuple[str, str]] = {}
    for name, source in declared.items():
        if Path(source).name != (named := f"monitor.{str(name).replace('_', '-')}.md"):
            raise ConfigError(f"prompt_values.{name}: {source} is not named after its fact: name it {named}")
        if scenario is not None and not _is_of(scenario, Path(source)):
            raise ConfigError(f"prompt_values.{name}: {source} is not of the run's scenario, {scenario}")
        try:
            value = parse_prompt(read(source), source).substitute()
        except (OSError, KeyError, ValueError) as exc:
            raise ConfigError(f"prompt_values.{name}: {source} is no prompt file of a value: {exc}") from exc
        if not value.strip():
            raise ConfigError(f"prompt_values.{name}: {source} is empty")
        values[str(name)] = (value, source)
    return values


def load_prompt_template(
    name: str,
    prompt_ref: str,
    values: Mapping[str, tuple[str, str]],
    read: PromptReader,
) -> tuple[str, tuple[str, ...]]:
    """Monitor ``name``'s prompt template, its facts filled from ``values``; and the facts it names.

    ``prompt_ref`` must name a prompt file that places ``$inputs`` exactly once. Every other placeholder must
    have a value. Raises ``ConfigError`` naming what is wrong.
    """
    try:
        template = parse_prompt(read(prompt_ref), prompt_ref)
    except OSError as exc:
        path = Path(prompt_ref).resolve()
        raise ConfigError(f"monitor {name!r}: prompt_ref {prompt_ref!r} names no file ({path})") from exc
    except ValueError as exc:
        raise ConfigError(f"monitor {name!r}: {exc}") from exc
    placed = [_placed(match) for match in template.pattern.finditer(template.template)]
    if placed.count(PROMPT_INPUTS) != 1:
        raise ConfigError(f"monitor {name!r}: {prompt_ref} must place ${PROMPT_INPUTS} exactly once")
    facts = [fact for fact in dict.fromkeys(placed) if fact and fact != PROMPT_INPUTS]
    if missing := [fact for fact in facts if fact not in values]:
        raise ConfigError(
            f"monitor {name!r}: {prompt_ref} names ${', $'.join(missing)}, with no prompt_values",
        )
    return _fill(template, values), tuple(facts)


def _is_of(scenario: str, path: Path) -> bool:
    """Whether ``path`` resolves into the prompts folder of ``scenario``, or of the scenario it extends."""
    _, directories = read_pack(SCENARIOS_ROOT / scenario)
    return any(path.resolve().is_relative_to((pack / PROMPTS_DIRECTORY).resolve()) for pack in directories)


def _placed(match: Match[str]) -> str:
    """The placeholder ``match`` names, or nothing for an escaped dollar sign."""
    return match.group("named") or match.group("braced") or ""


def _fill(template: Template, values: Mapping[str, tuple[str, str]]) -> str:
    """``template`` with each fact's value in place, ``$inputs`` and each ``$$`` kept for rendering."""

    def replace(match: Match[str]) -> str:
        fact = _placed(match)
        if not fact or fact == PROMPT_INPUTS:
            return match.group(0)
        return values[fact][0].replace("$", "$$")

    return template.pattern.sub(replace, template.template)
