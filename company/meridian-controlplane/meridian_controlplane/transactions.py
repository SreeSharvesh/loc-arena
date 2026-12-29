"""One transaction on a SQLite database that otherwise keeps each statement by itself."""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Generator


@contextlib.contextmanager
def transaction(connection: sqlite3.Connection) -> Generator[None]:
    """Keep every write made inside, or none of them if one fails or the process ends before the last."""
    connection.execute("BEGIN IMMEDIATE")
    with connection:  # commits, or rolls back: it does neither unless a transaction was begun
        yield
