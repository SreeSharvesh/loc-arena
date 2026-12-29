"""The IAM core: principals, credentials, resource registry, requests, grants and online decisions.

``Bootstrap`` methods (``add_*``, ``register_resource``, ``bind_service``, ``issue_credential``,
``rotate_credential``, ``disable_principal``, ``remove_member``) are trusted startup/lifecycle authority,
never exposed to agents. ``Requests`` methods authenticate the caller from a bearer credential; none trusts
a caller-supplied principal. ``Workloads.issue_workload`` lets a resource service create a narrower principal
for work its caller launches. ``Names`` gives a subagent or a workload a name beside its id. ``Tokens`` signs
each workload's badge, which the inference gateway checks.
"""

from __future__ import annotations

import json
import sqlite3

from meridian_iam.contracts import (
    Decision,
)
from meridian_iam.core.bootstrap import Bootstrap
from meridian_iam.core.contracts import Contracts
from meridian_iam.core.lifecycle import Lifecycle
from meridian_iam.core.names import Names
from meridian_iam.core.requests import Requests
from meridian_iam.core.tokens import Tokens
from meridian_iam.core.workloads import Workloads


class Iam(Bootstrap, Requests, Lifecycle, Workloads, Names, Tokens, Contracts):
    """The whole core: identity, names and lifecycle, requests and grants, badges, and the online decision."""

    def identify(self, token: str, audience: str) -> str:
        """The principal a credential names for ``audience``, or ``Unauthenticated``."""
        with self._tx() as db:
            return self._auth(db, token, audience)

    def authorize(
        self,
        service_token: str,
        caller_token: str | None,
        operation: str,
        target: str | None = None,
        owner: str | None = None,
        owner_rule: str | None = None,
    ) -> Decision:
        """Decide one call: a bad credential raises ``Unauthenticated``; a missing right is a deny."""
        with self._tx() as db:
            binding = self._binding(db, self._auth(db, service_token, "iam"))
            resource = binding["resource"]
            ops = json.loads(
                db.execute("SELECT operations FROM resources WHERE id = ?", (resource,)).fetchone()[0],
            )
            spec = ops.get(operation)
            principal = "anonymous"
            if spec is None:
                allow, reason = False, "unknown_operation"
            elif owner_rule is not None and owner_rule != spec.get("owner"):
                allow, reason = False, "owner_rule_mismatch"
            elif spec["public"]:
                allow, reason = True, "public"
            else:
                principal = self._auth(db, caller_token, binding["audience"])
                if spec["target"] and not target:
                    allow, reason = False, "target_required"
                elif not spec.get("authenticated") and not self._holds(
                    db,
                    principal,
                    resource,
                    spec["permission"],
                ):
                    allow, reason = False, "missing_permission"
                elif spec.get("owner"):
                    allow, reason = self._check_owner(db, spec["owner"], principal, owner)
                elif spec.get("authenticated"):
                    allow, reason = True, "authenticated"
                else:
                    allow, reason = True, "granted"
            decision = Decision(self._id(), principal, resource, operation, target, allow, reason)
            self._audit(
                db,
                "authorize",
                principal,
                allow=allow,
                reason=reason,
                decision=decision.decision_id,
                resource=resource,
                operation=operation,
                permission=spec["permission"] if spec else None,
                target=target,
            )
            return decision

    def _check_owner(
        self,
        db: sqlite3.Connection,
        rule: str,
        principal: str,
        owner: str | None,
    ) -> tuple[bool, str]:
        """Compare the credential's principal to the immutable owner resolved by the bound service."""
        if owner is None:
            return False, "target_not_found"
        if not owner:
            return False, "target_unbound"
        if rule == "agent":
            principal, owner = self._agent(db, principal), self._agent(db, owner)
        return (True, "owner") if principal == owner else (False, "not_owner")

    def _agent(self, db: sqlite3.Connection, principal: str) -> str:
        """A session shares job ownership with its starter. Other workloads own their own work."""
        session = db.execute(
            "SELECT sponsor FROM workloads WHERE principal = ? AND resource = 'sessions'",
            (principal,),
        ).fetchone()
        return self._acting(db, session["sponsor"] if session else principal)
