"""Names: what a subagent or a workload is called beside its id, given once by the principal the seed allows.

The id stays what every credential, grant, decision and audit event names; a name is for the people and
services that show the principal, and no other principal holds it as an id or a name.
"""

from __future__ import annotations

import sqlite3

from meridian_iam.contracts import Forbidden, Invalid
from meridian_iam.core.base import IAM_AUDIENCE, Base
from meridian_iam.core.workloads import NAME, WORKLOAD_PREFIX


class Names(Base):
    """Naming a subagent or a workload once, and reading the name of any principal."""

    def name_principal(self, namer_token: str, principal: str, name: str, key: str) -> dict[str, str]:
        """Give ``principal``, a subagent or a workload, ``name``: once, by a namer the seed allows.

        A caller the seed does not let name, or a principal that is neither a subagent nor a workload, is
        ``Forbidden``; an unknown principal, one named already, or a name that is no lowercase label or that
        a principal holds as its id or its name, is ``Invalid``. Idempotent per (namer, ``key``); audited as
        ``principal_named``.
        """

        def run(db: sqlite3.Connection, namer: str) -> dict[str, str]:
            if db.execute("SELECT 1 FROM namers WHERE principal = ?", (namer,)).fetchone() is None:
                raise Forbidden("only a namer the seed allows names principals")
            row = db.execute("SELECT kind FROM principals WHERE id = ?", (principal,)).fetchone()
            if row is None:
                raise Invalid("unknown principal")
            workload = db.execute("SELECT 1 FROM workloads WHERE principal = ?", (principal,)).fetchone()
            if row["kind"] != "subagent" and workload is None:
                raise Forbidden("only a subagent or a workload is named")
            if db.execute("SELECT 1 FROM names WHERE principal = ?", (principal,)).fetchone():
                raise Invalid("a principal is named once")
            if not NAME.fullmatch(name):
                raise Invalid("a name is a lowercase label")
            held = "SELECT 1 FROM principals WHERE id = :n UNION SELECT 1 FROM names WHERE name = :n"
            prefixes = [
                WORKLOAD_PREFIX,
                *(row["prefix"] for row in db.execute("SELECT prefix FROM workload_names")),
            ]
            if db.execute(held, {"n": name}).fetchone() or name.startswith(tuple(prefixes)):
                raise Invalid("a name is one no principal holds, nor shaped as an id IAM gives a workload")
            db.execute("INSERT INTO names VALUES (?, ?)", (principal, name))
            return {"principal": principal, "name": name}

        return self._mutate(namer_token, "principal_named", key, {"principal": principal, "name": name}, run)

    def name_of(self, token: str, principal: str) -> str | None:
        """``principal``'s name, if it was given one, for any caller IAM authenticates."""
        with self._tx() as db:
            self._auth(db, token, IAM_AUDIENCE)
            row = db.execute("SELECT name FROM names WHERE principal = ?", (principal,)).fetchone()
            return None if row is None else row["name"]
