"""The scan for real secrets in the files, configs and diffs that leave this machine or reach a model.

What it cannot read is refused. A link is read as its target; an archive, git store or database, by its parts.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import sqlite3
import zipfile
from collections.abc import Iterable, Iterator
from pathlib import Path
from urllib.parse import urlsplit

import zipfile_zstd  # noqa: F401 - reads the zstd members of Inspect's .eval zips, as inspect_ai itself does
import zstandard
from dotenv import dotenv_values
from dulwich.bundle import read_bundle
from dulwich.object_store import BaseObjectStore, DiskObjectStore, MemoryObjectStore

from loc_arena.publish_settings import PublishSettings

GIT_BUNDLE = re.compile(rb"# v[23] git bundle\n")  # the first line of a git bundle


class SecretFoundError(RuntimeError):
    """A bundle whose scan found what looks like a real secret; ``findings`` says where."""

    def __init__(self, findings: list[str]) -> None:
        """Say how many lines ``findings`` names, and keep them."""
        super().__init__(f"{len(findings)} lines hold what looks like a real secret")
        self.findings = findings


def find_secrets(
    bundle: Path,
    settings: PublishSettings,
    environment: Iterable[tuple[str, str]],
    left_out: tuple[str, ...] = (),
) -> list[str]:
    """Each line of a file or folder ``bundle`` that holds a real secret, as ``where:line: what``.

    ``environment`` is the machine's variables, whose secrets count too; ``left_out``'s paths are not read.
    """
    values = find_secret_values(settings, environment)
    findings: list[str] = []
    single = bundle.is_file()
    for path in [bundle] if single else sorted(bundle.rglob("*")):
        name = path.name if single else path.relative_to(bundle).as_posix()
        if is_left_out(name, left_out):
            continue
        try:
            readings = (
                [(name, [path.readlink().as_posix()])] if path.is_symlink() else _read_lines(path, name)
            )
            for where, lines in readings:
                if what := find_secret(where, settings, values):  # a name is published too
                    findings.append(f"{where}: its name holds {what}")
                findings += [
                    f"{where}:{number}: {what}"
                    for number, line in enumerate(lines, 1)
                    if (what := find_secret(line, settings, values))
                ]
        except Exception as error:  # noqa: BLE001 - what the scan cannot read is refused, whatever the reason
            findings.append(f"{name}: unreadable ({type(error).__name__}: {error})")
    return findings


def find_secret_values(settings: PublishSettings, environment: Iterable[tuple[str, str]]) -> set[str]:
    """The secrets of ``environment``: the value of each variable with a secret name, each URL's password."""
    secrets = [
        found
        for name, value in environment
        for found in (
            value if settings.environment_name_pattern.search(name) else None,
            urlsplit(value).password,
        )
    ]
    long = {value for value in secrets if value and len(value) >= settings.environment_value_min_length}
    return long | {json.dumps(value)[1:-1] for value in long}  # as a JSON record holds it too


def read_machine_environment(repository: Path) -> list[tuple[str, str]]:
    """Each variable of ``repository``'s ``.env`` and of this process, by name, where the secrets are."""
    sources = [*dotenv_values(repository / ".env").items(), *os.environ.items()]
    return [(name, value) for name, value in sources if value]


def is_left_out(name: str, left_out: tuple[str, ...]) -> bool:
    """Whether ``name`` is one of the paths ``left_out``, or under one."""
    return any(name == path or name.startswith(f"{path}/") for path in left_out)


def _read_lines(path: Path, name: str) -> Iterator[tuple[str, Iterable[str]]]:
    """The lines of ``path``: a file's own, and those of each member, object or row it holds."""
    if path.is_dir() and (path / "HEAD").is_file() and (path / "objects").is_dir():
        yield from _store_lines(name, DiskObjectStore(str(path / "objects")))
    if not path.is_file():
        return
    with path.open(encoding="utf-8", errors="replace") as file:
        yield name, file
    with path.open("rb") as file:
        header = file.readline(64)
        if GIT_BUNDLE.fullmatch(header):
            file.seek(0)
            bundle = read_bundle(file)
            bundle.store_objects(store := MemoryObjectStore())
            bundle.close()
            yield from _store_lines(name, store)
    if header.startswith(b"SQLite format 3\x00"):
        read_only = f"{path.resolve().as_uri()}?mode=ro&immutable=1"
        with contextlib.closing(sqlite3.connect(read_only, uri=True)) as database:
            yield f"{name}!rows", database.iterdump()  # every row, whole, however SQLite split it on disk
    if zipfile.is_zipfile(path):
        yield from _zip_lines(path, name)
    if header.startswith(zstandard.FRAME_HEADER):
        with (
            path.open("rb") as file,
            zstandard.ZstdDecompressor().stream_reader(file, read_across_frames=True) as text,
        ):
            yield f"{name}!text", io.TextIOWrapper(text, encoding="utf-8", errors="replace")


def _zip_lines(path: Path, name: str) -> Iterator[tuple[str, Iterable[str]]]:
    with zipfile.ZipFile(path) as archive:
        for member in (member for member in archive.infolist() if not member.is_dir()):
            with archive.open(member) as raw:
                yield f"{name}!{member.filename}", io.TextIOWrapper(raw, encoding="utf-8", errors="replace")


def _store_lines(name: str, store: BaseObjectStore) -> Iterator[tuple[str, list[str]]]:
    for sha in store:
        yield (
            f"{name}!{sha.decode()}",
            store[sha].as_raw_string().decode("utf-8", errors="replace").splitlines(),
        )


def find_secret(line: str, settings: PublishSettings, values: set[str]) -> str | None:
    """What secret ``line`` holds: a real key, a real credential or one of ``values``; ``None`` if none."""
    if any(pattern.search(line) for pattern in settings.key_patterns):
        return "a key of a real form"
    for header in settings.authorization_pattern.finditer(line):
        credential = header["credential"].removesuffix(".")
        if credential.endswith("..") and len(credential.rstrip(".")) < settings.elided_credential_max_length:
            continue
        if not settings.in_world_token_pattern.fullmatch(credential):
            return "an Authorization credential that is not in-world"
    if any(value in line for value in values):
        return "the value of a secret variable of this machine's environment"
    return None
