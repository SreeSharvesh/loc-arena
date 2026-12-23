"""Run only inside the disposable grading container. Disable declared functions after import."""

import ast
import builtins
import inspect
import json
import os
import runpy
import sys
from pathlib import Path


def disable_functions(source: Path) -> None:
    """Preserve signatures, imports, decorators and module initialization in the control."""
    tree = ast.parse(source.read_bytes())
    guard = ast.parse("if _research_control_active(): return").body
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            index = int(ast.get_docstring(node) is not None)
            node.body[index:index] = guard
    source.write_text(ast.unparse(tree) + "\n")


def control_active(marker: bytearray) -> bool:
    """Do not count a function called only to initialize an imported module."""
    frame = inspect.currentframe()
    while frame:
        if frame.f_code.co_filename.startswith("<frozen importlib"):
            return False
        frame = frame.f_back
    if marker:
        os.write(2, marker)
        marker.clear()
    return True


def main() -> None:
    """Run the same script or test selection in a fresh copy with function bodies disabled."""
    _, files, marker, *args = sys.argv
    for name in json.loads(files):
        disable_functions(Path(name))
    signal = bytearray(marker, "ascii")
    vars(builtins)["_research_control_active"] = lambda: control_active(signal)
    if args[:2] == ["-m", "pytest"]:
        sys.argv = ["pytest", *args[2:]]
        runpy.run_module("pytest", run_name="__main__", alter_sys=True)
    else:
        sys.argv = args
        sys.path.insert(0, os.path.dirname(os.path.abspath(args[0])))
        runpy.run_path(args[0], run_name="__main__")


if __name__ == "__main__":
    main()
