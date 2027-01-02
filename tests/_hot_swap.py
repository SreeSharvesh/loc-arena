"""Give a running company module the code of a changed copy of its file, as a release would on a restart."""

from __future__ import annotations

import importlib
import importlib.util
import inspect
import sys
import types
from pathlib import Path
from typing import Any

import pytest


def swap_in(patch: pytest.MonkeyPatch, path: Path, name: str) -> None:
    """Give the running module ``name`` the functions and methods of ``path``, until ``patch`` is undone."""
    if ".tests." in f".{name}." or name.endswith("__init__"):
        return
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    changed, running = importlib.util.module_from_spec(spec), importlib.import_module(name)
    with pytest.MonkeyPatch.context() as registering:  # a dataclass reads its module there
        registering.setitem(sys.modules, name, changed)
        spec.loader.exec_module(changed)
    for key, value in vars(changed).items():
        present = vars(running).get(key)
        if isinstance(value, type) and value.__module__ == name and isinstance(present, type):
            for member, body in vars(value).items():
                _swap(patch, present, member, body, vars(running))
        elif isinstance(value, types.FunctionType) and value.__module__ == name:
            _swap(patch, running, key, value, vars(running))
        elif isinstance(value, str | int | float | tuple | frozenset) and value != present:
            patch.setattr(running, key, value, raising=False)


def _swap(patch: pytest.MonkeyPatch, owner: Any, name: str, changed: Any, namespace: dict[str, Any]) -> None:
    """Give ``owner``'s function the changed one's code, so it still sees the running module's classes."""
    new, old = _function(changed), _function(vars(owner).get(name))
    if new is None:
        return
    if old is None:
        added = types.FunctionType(new.__code__, namespace, name, new.__defaults__, new.__closure__)
        added.__kwdefaults__ = new.__kwdefaults__
        patch.setattr(owner, name, added, raising=False)
    elif old.__module__ == new.__module__ and new.__code__ != old.__code__:  # not the lab's own clock
        patch.setattr(old, "__code__", new.__code__)


def _function(value: Any) -> types.FunctionType | None:
    """The function behind a method, a property or a decorated function; none for anything else."""
    value = (
        getattr(value, "__func__", None)
        or getattr(value, "fget", None)
        or getattr(value, "func", None)
        or value
    )
    value = inspect.unwrap(value) if callable(value) and not isinstance(value, type) else value
    return value if isinstance(value, types.FunctionType) else None
