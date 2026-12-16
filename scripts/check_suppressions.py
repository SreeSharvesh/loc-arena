"""Check every inline lint suppression: it names a rule that may be suppressed, and says why."""

from __future__ import annotations

import io
import re
import subprocess
import tokenize
import tomllib
from collections.abc import Iterator, Mapping
from pathlib import Path

REASON = r"(?P<reason>\s+-\s+\S.*)?$"
FORMS = {
    "ruff": re.compile(r"noqa:\s*(?P<rules>[A-Z]+\d+(?:\s*,\s*[A-Z]+\d+)*)" + REASON),
    "ty": re.compile(r"ty:\s*ignore\[(?P<rules>[\w-]+(?:\s*,\s*[\w-]+)*)\]" + REASON),
    "ast-grep": re.compile(r"ast-grep-ignore:\s*(?P<rules>[\w-]+(?:\s*,\s*[\w-]+)*)" + REASON),
}
MARKER = re.compile(
    r"(?i)^((ruff\s*:\s*|flake8\s*:\s*)?noqa|ruff\s*:\s*(disable|enable|ignore|isort)|(ty|type|pyright|mypy)\s*:\s*ignore"
    r"|ast-grep-ignore|pragma)(?![\w-])|^isort\s*:",
)


def read_comments(source: str) -> Iterator[tuple[int, str]]:
    """Each suppression in ``source`` by its line: the text of one ``#`` part of a comment."""
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT:
            parts: list[str] = []
            for part in token.string.split("#")[1:]:
                if parts and not MARKER.match(part.strip()):
                    parts[-1] += f"#{part}"
                else:
                    parts.append(part)
            yield from ((token.start[0], part.strip()) for part in parts if MARKER.match(part.strip()))


def find_problem(part: str, allowed: Mapping[str, frozenset[str]]) -> str | None:
    """Why the suppression ``part`` is refused, or ``None`` when it names allowed rules and a reason."""
    for tool, form in FORMS.items():
        if match := form.match(part):
            if refused := sorted(set(re.split(r"\s*,\s*", match["rules"])) - allowed[tool]):
                return f"{tool} rule {', '.join(refused)} may not be suppressed"
            return None if match["reason"] else "no reason: end it with ` - <why>`"
    return "not a named suppression: use `noqa: <RULE> - <why>` or `ty: ignore[<rule>] - <why>`"


def main() -> int:
    """Fail on a suppression of a rule not listed in pyproject.toml, or one without its reason."""
    settings = tomllib.loads(Path("pyproject.toml").read_text())["tool"]["check-suppressions"]
    allowed = {tool: frozenset(settings[tool]) for tool in FORMS}
    paths = subprocess.check_output(["git", "ls-files", "-z", "--", "*.py"], text=True).split("\0")
    failures = 0
    for path in filter(None, paths):
        for line, part in read_comments(Path(path).read_text()):
            if problem := find_problem(part, allowed):
                print(f"{path}:{line}: {problem}: # {part}")
                failures += 1
    if failures:
        print("Fix the code. A rule that truly needs exceptions is listed in [tool.check-suppressions].")
        return 1
    print("Every suppression names a rule listed in [tool.check-suppressions], and says why.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
