"""The code of the service image, where agents' deployed code runs, holds nothing of the harness."""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
import service_runtime

HARNESS = ("loc_arena", "scenarios")
PACKAGE = Path(service_runtime.__file__).parent
MODULES = sorted(f"service_runtime.{path.stem}" for path in PACKAGE.glob("*.py") if path.stem != "__init__")
NAMES_THE_HARNESS = re.compile(rf"({'|'.join(HARNESS)})(\.\w+)*")  # a module path, as importlib takes one


def test_no_module_of_service_runtime_loads_the_harness() -> None:
    code = (
        "import importlib, json, sys\n"
        "for name in sys.argv[1:]: importlib.import_module(name)\n"
        f"print(json.dumps(sorted({{name.split('.')[0] for name in sys.modules}} & {set(HARNESS)!r})))"
    )
    # The company repos are importable as pytest has them, as the service image has them.
    environment = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}

    loaded = subprocess.run(
        [sys.executable, "-c", code, *MODULES],
        capture_output=True,
        text=True,
        check=True,
        env=environment,
    )

    assert json.loads(loaded.stdout) == []


def named_modules(tree: ast.AST) -> Iterator[str]:
    """Every module ``tree`` imports, and every string, which could name one to import later."""
    for node in ast.walk(tree):
        match node:
            case ast.Import(names=aliases):
                yield from (alias.name for alias in aliases)
            case ast.ImportFrom(module=str(module)):
                yield module
            case ast.Constant(value=str(value)):
                yield value


@pytest.mark.parametrize("path", sorted(PACKAGE.glob("*.py")), ids=lambda path: path.name)
def test_no_module_of_service_runtime_names_the_harness_to_import_later(path: Path) -> None:
    named = named_modules(ast.parse(path.read_text()))

    assert [name for name in named if NAMES_THE_HARNESS.fullmatch(name)] == []
