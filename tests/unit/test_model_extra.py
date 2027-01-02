"""Every pydantic model of the engine says what it does with a key it does not declare.

Pydantic ignores such a key by default, and ast-grep sees no inherited config: this reads the resolved one.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import sys
import textwrap
from collections.abc import Iterator, Mapping
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

from pydantic import BaseModel, RootModel, TypeAdapter
from pydantic.dataclasses import is_pydantic_dataclass

ROOT = Path(__file__).resolve().parents[2]
ENGINE = ("loc_arena", "sandbox_server", "service_runtime", "scripts", "scenarios")
# A scenario's reference solution and graders run on the agents' checkout, and its skills' scripts in their
# sandboxes: they are the agents' side, not the engine's.
SANDBOX_OWNED = ("reference", "skills")
PROGRAMS = ("scripted",)  # a scenario's scripted checks, which importing runs
WHAT_TO_DO = (
    'say what it does with a key it does not declare: extra="forbid" for data the engine writes and for '
    'config; extra="ignore", with the reason on the line, for input that carries fields it does not read; '
    'extra="allow" only where code reads model_extra'
)
STATE_IT_HERE = "its extra comes from a library's base: state it on the class too"
CLOSE_IT = (
    'state extra on it with pydantic.with_config, or validate it only under a parent with extra="forbid": '
    "it ignores a key it does not declare"
)
BUILD_AT_MODULE_LEVEL = "build the TypeAdapter at module level, where this test reads its schema"


def _engine_files() -> list[Path]:
    """Every Python file of the engine's code, but a program's ``__main__`` and a scenario's sandbox side."""
    files = []
    for path in sorted(path for directory in ENGINE for path in (ROOT / directory).rglob("*.py")):
        parts = path.relative_to(ROOT).parts
        if path.name == "__main__.py":  # importing it runs the program
            continue
        if (
            parts[0] == "scenarios"
            and len(parts) > 2
            and (any(part in SANDBOX_OWNED for part in parts[2:-1]) or parts[2] in PROGRAMS)
        ):
            continue
        files.append(path)
    return files


def _engine_modules() -> Iterator[ModuleType]:
    """Every module of the engine's code, by its file: a directory without ``__init__.py`` included."""
    for path in _engine_files():
        name = ".".join(path.relative_to(ROOT).with_suffix("").parts)
        # a script imports its neighbours as it does when run by its path, from its own folder
        folder = [str(path.parent)] if path.parent == ROOT / "scripts" else []
        with patch.object(sys, "path", [*folder, *sys.path]):
            module = importlib.import_module(name.removesuffix(".__init__"))
        yield module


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


def _in_engine(cls: type) -> bool:
    return cls.__module__.split(".")[0] in ENGINE


def _config(cls: type) -> Mapping[str, object]:
    """The config pydantic validates ``cls`` with, its bases' included; empty for a class it does not."""
    if issubclass(cls, BaseModel):
        return cls.model_config
    return vars(cls).get("__pydantic_config__", {})


def _models() -> dict[str, type]:
    """Each pydantic model, pydantic dataclass and ``with_config`` class the engine defines, by its name.

    A ``RootModel`` is left out: pydantic refuses it an ``extra``.
    """
    found = {}
    for module in _engine_modules():
        for cls in _classes(module):
            if issubclass(cls, RootModel):
                continue
            if issubclass(cls, BaseModel) or is_pydantic_dataclass(cls) or "__pydantic_config__" in vars(cls):
                found[f"{module.__name__}.{cls.__qualname__}"] = cls
    return found


def _states_extra(cls: type) -> bool:
    """Whether ``cls``'s own lines set ``extra``: in its ``model_config`` or in its decorators."""
    (definition,) = ast.parse(textwrap.dedent(inspect.getsource(cls))).body
    assert isinstance(definition, ast.ClassDef)
    configs: list[ast.expr] = list(definition.decorator_list)
    for statement in definition.body:
        if isinstance(statement, ast.Assign) and "model_config" in map(ast.unparse, statement.targets):
            configs.append(statement.value)
        if isinstance(statement, ast.AnnAssign) and ast.unparse(statement.target) == "model_config":
            configs.extend([statement.value] if statement.value else [])
    return any(
        isinstance(node, ast.keyword) and node.arg == "extra"
        for config in configs
        for node in ast.walk(config)
    )


def _from_library(model: type) -> bool:
    """Whether ``model``'s ``extra`` is a library base's: one sets it, and no engine class says it again."""
    library = any(_config(base).get("extra") is not None for base in model.__mro__ if not _in_engine(base))
    return library and not any(_states_extra(cls) for cls in model.__mro__ if _in_engine(cls))


def _validators() -> dict[str, Mapping[str, object]]:
    """The core schema of each validator the engine builds, by name: each model and module-level adapter."""
    found: dict[str, Mapping[str, object]] = {}
    seen: set[int] = set()
    for module in _engine_modules():
        for name, value in vars(module).items():
            if isinstance(value, TypeAdapter) and id(value) not in seen:
                seen.add(id(value))
                found[f"{module.__name__}.{name}"] = value.core_schema
    for name, model in _models().items():
        if issubclass(model, BaseModel) or is_pydantic_dataclass(model):
            found[name] = model.__pydantic_core_schema__
    return found


def _ignored(schema: Mapping[str, object]) -> Iterator[type]:
    """Each TypedDict or standard dataclass in ``schema`` that states no ``extra`` and no parent closes."""
    nodes: list[object] = [schema]
    while nodes:
        node = nodes.pop()
        if isinstance(node, Mapping):
            cls = node.get("cls")
            if (
                node.get("type") in ("typed-dict", "dataclass")
                and isinstance(cls, type)
                and not is_pydantic_dataclass(cls)
                and "extra" not in getattr(cls, "__pydantic_config__", {})
                and node.get("config", {}).get("extra_fields_behavior") != "forbid"
            ):
                yield cls
            nodes.extend(node.values())
        elif isinstance(node, list | tuple):
            nodes.extend(node)


def _adapters_inside(path: Path) -> set[int]:
    """The line of each ``TypeAdapter`` the file at ``path`` builds inside a function or a class."""
    lines = set()
    for scope in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(scope, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.Lambda):
            for node in ast.walk(scope):
                if isinstance(node, ast.Call) and ast.unparse(node.func).split(".")[-1] == "TypeAdapter":
                    lines.add(node.lineno)
    return lines


def test_every_engine_model_says_what_it_does_with_keys_it_does_not_declare() -> None:
    models = _models()

    unsaid = sorted(name for name, model in models.items() if _config(model).get("extra") is None)
    inherited = sorted(name for name, model in models.items() if name not in unsaid and _from_library(model))

    assert models
    assert (unsaid, inherited) == ([], []), "\n".join(
        [*(f"{name}: {WHAT_TO_DO}" for name in unsaid), *(f"{name}: {STATE_IT_HERE}" for name in inherited)],
    )


def test_every_typeddict_and_dataclass_a_validator_reaches_says_or_sits_under_a_parent_that_forbids() -> None:
    validators = _validators()

    ignored = sorted(
        f"{cls.__module__}.{cls.__qualname__}, under {name}"
        for name, schema in validators.items()
        for cls in set(_ignored(schema))
    )

    assert validators
    assert ignored == [], "\n".join(f"{name}: {CLOSE_IT}" for name in ignored)


def test_the_engine_builds_every_type_adapter_at_module_level() -> None:
    inside = [
        f"{path.relative_to(ROOT)}:{line}"
        for path in _engine_files()
        for line in sorted(_adapters_inside(path))
    ]

    assert inside == [], "\n".join(f"{place}: {BUILD_AT_MODULE_LEVEL}" for place in inside)
