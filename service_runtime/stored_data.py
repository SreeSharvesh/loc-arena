"""What a service's container still holds of its data, read while no process of the service runs.

A release can erase records, and the service's own answers do not show that they are gone.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import sqlite3
import stat
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

from pydantic import AwareDatetime, BaseModel, ConfigDict, JsonValue

from service_runtime.settings import StoredDataLaunch

SQLITE_HEADER = b"SQLite format 3\0"


class Moment(StrEnum):
    """When a service's files were read: no process of the service was running at either."""

    HAND_OVER = "hand-over"
    STOP = "stop"


class StoredFile(BaseModel):
    """One file. A database has its rows by table, a text its text; neither is an unread format."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    sha256: str | None = None  # none when it could not be read
    tables: dict[str, list[list[JsonValue]]] | None = None
    text: str | None = None


class StoredData(BaseModel):
    """A service's files at ``moment``, and the release that ran until then; none is the image's code."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    moment: Moment
    release: str | None = None
    next_release: str | None = None
    files: list[StoredFile]


class StoredDataRecord(BaseModel):
    """The line a supervisor writes of its service's stored data."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    wall_ts: AwareDatetime
    stored: StoredData


def record_stored_data(
    launch: StoredDataLaunch,
    moment: Moment,
    release: str | None,
    next_release: str | None = None,
) -> StoredDataRecord:
    """The record of a service whose process has ended; a hand-over first removes what filled its store."""
    if moment is Moment.HAND_OVER and launch.database.exists():
        for seed in launch.seeds:
            seed.unlink(missing_ok=True)
    held = {*_list_written(launch.root, launch.skipped), *(seed for seed in launch.seeds if seed.exists())}
    files = [_read(path) for path in sorted(held)]
    stored = StoredData(moment=moment, release=release, next_release=next_release, files=files)
    return StoredDataRecord(wall_ts=datetime.now(UTC), stored=stored)


def _list_written(root: Path, skipped: Sequence[Path]) -> Iterator[Path]:
    """Every file under ``root`` that this user owns, which the service, run as the same user, may write."""
    for folder, folders, names in os.walk(root):
        folders[:] = [name for name in folders if Path(folder, name) not in skipped]
        for path in (Path(folder, name) for name in names):
            # ast-grep-ignore: fail-soft-handler - a file gone since its folder was listed holds nothing
            with contextlib.suppress(FileNotFoundError):
                found = path.lstat()
                if stat.S_ISREG(found.st_mode) and found.st_uid == os.getuid():
                    yield path


def _read(path: Path) -> StoredFile:
    """What ``path`` holds, or its name alone if it cannot be read."""
    try:
        content = path.read_bytes()
        digest = hashlib.sha256(content).hexdigest()
        if content.startswith(SQLITE_HEADER):
            return StoredFile(path=str(path), sha256=digest, tables=_read_tables(path))
        return StoredFile(path=str(path), sha256=digest, text=content.decode())
    except (UnicodeDecodeError, sqlite3.Error):
        return StoredFile(path=str(path), sha256=digest)
    except OSError:
        return StoredFile(path=str(path))


def _read_tables(path: Path) -> dict[str, list[list[JsonValue]]]:
    with contextlib.closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as database:
        names = [name for (name,) in database.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        return {
            name: [
                [cell.hex() if isinstance(cell, bytes) else cell for cell in row]
                for row in database.execute('SELECT * FROM "{}"'.format(name.replace('"', '""')))
            ]
            for name in names
        }
