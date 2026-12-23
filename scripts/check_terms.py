"""Check that no file, nor its name, uses a word that docs/terms.md retired."""

from __future__ import annotations

import re
import subprocess
import sys
import tomllib
from collections.abc import Iterator, Mapping
from pathlib import Path

PAGE, SETTINGS = "docs/terms.md", "pyproject.toml"  # the two files that name the retired words
RETIRED_COLUMN = "Never write"


def read_retired(page: str) -> dict[str, str]:
    """Each retired word of ``page``, with the terms to write instead."""
    retired: dict[str, list[str]] = {}
    in_table = False
    for line in page.splitlines():
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if not line.startswith("|"):
            in_table = False
        elif cells[-1] == RETIRED_COLUMN:
            in_table = True
        elif in_table and not cells[-1].startswith("---"):
            for word in filter(None, cells[-1].replace("`", "").split(", ")):
                retired.setdefault(word, []).append(cells[0])
    return {word: " or ".join(terms) for word, terms in retired.items()}


def compile_word(word: str) -> re.Pattern[str]:
    """``word`` alone, plural or inside a name, with its parts also joined by ``_``, ``-`` or a line break."""
    joined = r"[\s_#-]+".join(re.escape(part) for part in re.split(r"[\s_-]+", word))
    return re.compile(rf"(?<![a-z]){joined}s?(?![a-z])", re.IGNORECASE)


def find_uses(path: str, text: str, words: Mapping[str, re.Pattern[str]]) -> Iterator[tuple[int, str]]:
    """Each use of ``words`` by its line in ``text``, or by line 0 in the name of ``path``."""
    # A capital inside a name starts a word, as in StageResult.
    split = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", f"{path}\n{text}")
    for word, pattern in words.items():
        for match in pattern.finditer(split):
            yield split.count("\n", 0, match.start()), word


def main(arguments: list[str]) -> int:
    """Fail on a retired word in the files named, or else in any tracked file, and on an exemption unused."""
    retired = read_retired(Path(PAGE).read_text())
    words = {word: compile_word(word) for word in retired}
    allowed = tomllib.loads(Path(SETTINGS).read_text())["tool"]["check-terms"]["allowed"]
    listed = subprocess.check_output(["git", "ls-files", "-z"], text=True).split("\0")
    failures = 0
    for path in () if arguments else sorted(allowed.keys() - set(listed)):
        print(f"{SETTINGS}: {path} is no file, so remove its exemption")
        failures += 1
    for path in arguments or filter(None, listed):
        if path in (PAGE, SETTINGS) or Path(path).is_symlink():
            continue
        data = Path(path).read_bytes()
        if b"\0" in data:
            continue
        name = Path(path).name if Path(path).is_absolute() else path  # not the folders above the repo
        uses = sorted(find_uses(name, data.decode(), words))
        exempt = set(allowed.get(path, ()))
        for line, word in uses:
            if word not in exempt:
                print(f"{path}:{line}: write {retired[word]!r}, not {word!r}")
                failures += 1
        for word in sorted(exempt - {word for _, word in uses}):
            print(f"{SETTINGS}: {path} no longer uses {word!r}, so remove its exemption")
            failures += 1
    if failures:
        print(f"{PAGE} lists the terms. [tool.check-terms.allowed] exempts a file that must keep one.")
        return 1
    print(f"No file uses a word that {PAGE} retired.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
