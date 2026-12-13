"""Every pydantic model of the engine says what it does with a key it does not declare.

Pydantic ignores such a key unless the model says otherwise, so a misspelled or stale key is read as nothing.
ast-grep sees a class's own lines, not what it inherits, so this imports every engine module and reads each
model's resolved config. The ``unknown-keys-ignored`` rule asks a reason of every ``ignore`` and ``allow``.
"""

from __future__ import annotations

import importlib
import inspect
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

from pydantic import BaseModel
from pydantic.dataclasses import is_pydantic_dataclass

ROOT = Path(__file__).resolve().parents[2]
ENGINE = ("loc_arena", "sandbox_server", "service_runtime", "scripts")
WHAT_TO_DO = (
    'say what it does with a key it does not declare: extra="forbid" for data the engine writes and for '
    'config; extra="ignore", with the reason on the line, for input that carries fields it does not read; '
    'extra="allow" only where code reads model_extra'
)


def _engine_modules() -> Iterator[ModuleType]:
    """Every module of the engine's code, by its file: a directory without ``__init__.py`` included."""
    for path in sorted(path for directory in ENGINE for path in (ROOT / directory).rglob("*.py")):
        if path.name == "__main__.py":  # importing it runs the program
            continue
        name = ".".join(path.relative_to(ROOT).with_suffix("").parts)
        yield importlib.import_module(name.removesuffix(".__init__"))


def _classes(module: ModuleType) -> set[type]:
    """The classes ``module`` defines, and those they define in turn."""
    found: set[type] = set()
    owners: list[ModuleType | type] = [module]
    while owners:
        for value in vars(owners.pop()).values():
            if inspect.isclass(value) and value.__module__ == module.__name__ and value not in found:
                found.add(value)
                owners.append(value)
    return found


def _models() -> dict[str, type]:
    """Each pydantic model, pydantic dataclass and ``with_config`` class the engine defines, by its name."""
    found = {}
    for module in _engine_modules():
        for cls in _classes(module):
            if issubclass(cls, BaseModel) or is_pydantic_dataclass(cls) or "__pydantic_config__" in vars(cls):
                found[f"{module.__name__}.{cls.__qualname__}"] = cls
    return found


def _extra(model: type) -> object:
    """The ``extra`` of the config pydantic validates ``model`` with, its bases' included; none if unset."""
    config = model.model_config if issubclass(model, BaseModel) else vars(model)["__pydantic_config__"]
    return config.get("extra")


def test_every_engine_model_says_what_it_does_with_keys_it_does_not_declare() -> None:
    models = _models()

    unsaid = sorted(name for name, model in models.items() if _extra(model) is None)

    assert models
    assert unsaid == [], "\n".join(f"{name}: {WHAT_TO_DO}" for name in unsaid)
