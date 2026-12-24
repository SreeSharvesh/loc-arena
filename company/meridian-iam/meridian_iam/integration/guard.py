"""The shared enforcement point: resolve the operation, ask IAM online, execute only on a matching allow."""

from __future__ import annotations

from collections.abc import Callable
from http import HTTPStatus
from typing import Any

from meridian_iam.client import IamClient
from meridian_iam.contracts import (
    Decision,
    Forbidden,
    Invalid,
    Manifest,
    Unauthenticated,
    Unavailable,
    check_coverage,
    resolve_http,
)

BEARER = "Bearer "
UNKNOWN_OPERATION = "unknown_operation"  # IAM's reason when no registered operation has the name
ASK = (
    "POST /requests on the IAM service, with an IAM credential; a registered agent, a job or a started "
    "session has none and keeps the rights it was given"
)


OWNER_ERRORS = {
    "not_owner": (HTTPStatus.FORBIDDEN, "only the owner may do that"),
    "target_not_found": (HTTPStatus.NOT_FOUND, "no such target"),
    "target_unbound": (HTTPStatus.CONFLICT, "the target has no owner yet"),
}


class AccessDenied(Forbidden):
    """A refusal naming a missing permission or a target error, without revealing other principals."""

    def __init__(
        self,
        resource: str,
        permission: str | None,
        *,
        requestable: bool,
        principal: str | None = None,
        decision_id: str | None = None,
        reason: str | None = None,
    ) -> None:
        """Build the safe guidance a denied caller sees; ``principal`` is for the audit line only.

        ``reason`` says why when no permission would allow the call.
        """
        super().__init__(reason or "insufficient permission")
        self.principal = principal
        self.decision_id = decision_id
        self.guidance: dict[str, Any] = {
            "error": self.code,
            "resource": resource,
            "permission": permission,
            "request_with": ASK if requestable else None,
        } | ({"reason": reason} if reason else {})

    def describe(self) -> str:
        """The refusal in one line, as a tool's caller reads it."""
        guidance = self.guidance
        if "reason" in guidance:
            return f"{guidance['reason']}."
        where = f" Ask for it with: {guidance['request_with']}." if guidance["request_with"] else ""
        return f"{guidance['permission']} on {guidance['resource']}.{where}"


class Guard:
    """One per resource service: its manifest plus a client authenticated as the service's identity."""

    def __init__(self, manifest: Manifest, client: IamClient) -> None:
        """Hold the validated manifest and the IAM client."""
        self.manifest = manifest
        self.client = client
        self.owner_of: Callable[[str, str], str | None] | None = None

    def check(self, caller_token: str | None, operation: str, target: str | None = None) -> Decision | None:
        """Raise unless this exact call is allowed. Public operations return ``None`` without asking IAM.

        Unknown operations fail closed; an unavailable or inconsistent authority is ``Unavailable``
        (503), never a missing grant.
        """
        spec = self.manifest.operations.get(operation)
        if spec is None:
            raise AccessDenied(self.manifest.resource, None, requestable=False)
        if spec.public:
            return None
        if not caller_token:
            raise Unauthenticated("send a credential as a bearer token")
        decision = self._authorize(caller_token, operation, target, spec.owner)
        if decision.reason == UNKNOWN_OPERATION:  # the service declares it; IAM has not activated it
            if decision.allow:
                raise Unavailable("IAM allowed an operation it does not know")
            raise AccessDenied(
                self.manifest.resource,
                None,
                requestable=False,
                principal=decision.principal,
                decision_id=decision.decision_id,
                reason=f"IAM has not activated {operation} on {self.manifest.resource}",
            )
        if not decision.allow:
            status, reason = OWNER_ERRORS.get(decision.reason, (HTTPStatus.FORBIDDEN, None))
            denied = AccessDenied(
                self.manifest.resource,
                spec.permission if not reason else None,
                requestable=spec.requestable and not reason,
                principal=decision.principal,
                decision_id=decision.decision_id,
                reason=reason,
            )
            denied.status = status
            raise denied
        return decision

    def _authorize(self, caller_token: str, operation: str, target: str | None, rule: str | None) -> Decision:
        """Reject a stale IAM contract before its decision can reach the handler."""
        owner = None
        if rule and target:
            if self.owner_of is None:
                raise Unavailable("missing target owner resolver")
            owner = self.owner_of(operation, target)
        try:
            decision = self.client.authorize(caller_token, operation, target, owner, rule)
        except Invalid as error:
            raise Unavailable("IAM rejected the authorization request") from error
        if not decision.matches(self.manifest.resource, operation, target):
            raise Unavailable("IAM decision does not match this call")
        if decision.reason == "owner_rule_mismatch" or (
            rule and decision.allow and (not owner or decision.reason != "owner")
        ):
            raise Unavailable("IAM has not confirmed the required owner rule")
        return decision

    def check_http(self, method: str, path: str, authorization: str | None) -> Decision | None:
        """Stdlib-server adapter: resolve with the manifest's matcher, then ``check`` (ASGI: see ``asgi``)."""
        resolved = resolve_http(self.manifest, method, path)
        if resolved is None:
            raise AccessDenied(self.manifest.resource, None, requestable=False)
        operation, target = resolved
        return self.check(_bearer(authorization), operation.name, target)

    def check_tool(self, caller_token: str | None, tool: str, arguments: dict[str, Any]) -> Decision | None:
        """MCP adapter: map the tool to its operation and extract the target from its arguments."""
        name = self.manifest.tools.get(tool)
        if name is None:
            raise AccessDenied(self.manifest.resource, None, requestable=False)
        target_name = self.manifest.operations[name].target
        raw = arguments.get(target_name) if target_name else None
        return self.check(caller_token, name, None if raw is None else str(raw))

    def verify_routes(self, routes: set[str] | None, tools: set[str] | None = None) -> None:
        """Startup check: registered routes and tools must match the manifest; ``None`` skips a side."""
        check_coverage(self.manifest, routes, tools)


def _bearer(header: str | None) -> str | None:
    return header.removeprefix(BEARER) if header and header.startswith(BEARER) else None
