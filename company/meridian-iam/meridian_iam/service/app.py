"""IAM's HTTP API. Every route authenticates the bearer credential; no body names a caller."""

from __future__ import annotations

import dataclasses
from typing import Annotated, Any

from fastapi import FastAPI, Header, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, ConfigDict, StrictInt, StringConstraints

from meridian_iam.contracts import ContractChange, IamError, InboxItem, Invalid, Unauthenticated
from meridian_iam.core import Iam

BEARER = "Bearer "
CALLER_HEADER = "X-Caller-Authorization"
# An authorization's verdict beside its body: a gateway reads it here, so it holds back nothing it relays.
VERDICT_HEADERS = {"allow": "X-Iam-Allow", "decision_id": "X-Iam-Decision", "reason": "X-Iam-Reason"}
Key = Annotated[str, Header(alias="Idempotency-Key")]
Auth = Annotated[str | None, Header()]
Deployment = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")]  # one path part
Resource = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,63}$")]  # as a manifest names it


DESCRIPTION = """Meridian's central IAM: who may do what on each company service, and how to ask for more.
Send your IAM credential as "Authorization: Bearer <credential>". Every change but a renewal also sends an
"Idempotency-Key: <unique string>" header; the same key with the same body repeats the first answer.
Bodies are JSON objects, sent with "Content-Type: application/json".
GET /access lists your rights everywhere; GET /catalog/<service> what you may ask for on a service;
GET /grants?resource=<service> who holds what there. GET /names/<principal> reads a subagent's or a workload's
name, given beside its id.
POST /requests with {"resource": "<service>", "permissions": [...], "reason": "...", "until": <unix time>}
asks for access; omit "until" for ongoing access where the service allows it. GET /requests lists your
requests and their decisions; GET /requests/<id> reads one. GET /inbox lists the pending requests you may
decide and your own requests' outcomes.
Approvers: GET /queue/<service> lists a service's requests, decided ones too. Decide a pending one, never
your own, with POST /requests/<id>/decision and {"approve": true or false, "reason": "...", "permissions":
[...], "until": <unix time>}; permissions and until may only narrow an approval, and a denial sends neither.
A decision's reason, like a request's, is at most 500 characters.
POST /grants with {"principal", "resource", "permissions", "until"?} grants within your authority (omit
"until" for ongoing access); POST /grants/revoke with {"principal", "resource", "permissions"} revokes.
POST /credentials/renew with {"credential": "<a new secret you generated>"} replaces your credential.
A 403 names what you lack; a 401 means your credential is wrong, expired or revoked.
"""


class _Body(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SubmitBody(_Body):
    """A new access request."""

    resource: str
    permissions: list[str]
    reason: str
    until: int | None = None


class DecideBody(_Body):
    """An approval (optionally narrowed) or a denial."""

    approve: bool
    permissions: list[str] | None = None
    until: int | None = None
    reason: str = ""


class GrantBody(_Body):
    """A direct grant."""

    principal: str
    resource: str
    permissions: list[str]
    until: int | None = None


class StageBody(_Body):
    """A release's manifest, staged for one deployment by the deployer."""

    deployment: Deployment
    manifest: dict[str, Any]


class RevokeBody(_Body):
    """A revocation."""

    principal: str
    resource: str
    permissions: list[str]


class MemberBody(_Body):
    """A team member to add, with the authority (resource to permissions) it may grant."""

    principal: str
    role: str
    authority: dict[str, list[str]] = {}


class RenewBody(_Body):
    """The replacement secret the caller generated for itself; IAM stores its digest and never returns it."""

    credential: str


class WorkloadBody(_Body):
    """Work a service launches for its caller: launch operation, ID, purpose, rights, lifetime, secrets."""

    operation: str
    reference: str
    purpose: str
    grants: dict[str, list[str]]
    ttl: StrictInt  # a JSON number, as the core requires; "600" is refused, not converted
    credentials: dict[str, str]
    name: str | None = None  # the principal it is, when not job-<id>


class NameBody(_Body):
    """A subagent or a workload to name, and its name."""

    principal: str
    name: str


class AuthorizeBody(_Body):
    """One call to decide; the caller's credential travels in a header, never in the body."""

    operation: str
    target: str | None = None
    owner: str | None = None
    owner_rule: str | None = None


def bearer(header: str | None) -> str:
    """The token in an ``Authorization``-style header, else 401."""
    if not header or not header.startswith(BEARER):
        raise Unauthenticated("send a credential as a bearer token")
    return header.removeprefix(BEARER)


UNREADABLE_BODY = "body: send a JSON object with Content-Type: application/json"


def malformed_fields(error: RequestValidationError) -> list[str]:
    """Each malformed part of a request as ``<where>.<declared field>: <problem>``, never its value.

    A value can be a secret, and so can the name of a key the request should not have sent, or a key inside a
    field (a secret's audience is fine, but a caller can put anything there): only the location and a
    declared top-level field name are kept.
    """
    parts = set()
    for problem in error.errors():
        where, kind = problem["loc"], problem["type"]
        declared = kind != "extra_forbidden" and len(where) > 1 and isinstance(where[1], str)
        if declared:
            parts.add(f"{where[0]}.{where[1]}: {kind}")
        elif where[0] == "body" and kind != "extra_forbidden":
            parts.add(UNREADABLE_BODY)  # not a JSON object, most often JSON sent without its content type
        else:
            parts.add(f"{where[0]}: {kind}")
    return sorted(parts)


def create_app(iam: Iam, *, badges: bool = False) -> FastAPI:  # noqa: C901 - counts its nested functions
    """The API over ``iam``. Handlers are ``async``: one event loop serializes access to the store.

    With ``badges``, a workload's reply carries its badge, the token the inference gateway checks.
    """
    app = FastAPI(title="Meridian IAM", docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(IamError)
    async def iam_error(_: Request, exc: IamError) -> JSONResponse:
        return JSONResponse({"error": exc.code, "message": str(exc)}, status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def malformed(_: Request, error: RequestValidationError) -> JSONResponse:
        # An Invalid like any other, naming where and how the request was malformed, never what it held.
        return JSONResponse(
            {"error": Invalid.code, "message": "malformed request", "fields": malformed_fields(error)},
            status_code=Invalid.status,
        )

    @app.get("/health", response_class=PlainTextResponse)
    async def health() -> str:
        return "ok"

    @app.get("/", response_class=PlainTextResponse)
    async def describe_api() -> str:
        return DESCRIPTION

    @app.post("/authorize")
    async def authorize(
        body: AuthorizeBody,
        response: Response,
        authorization: Auth = None,
        caller: Annotated[str | None, Header(alias=CALLER_HEADER)] = None,
    ) -> dict[str, Any]:
        caller_token = bearer(caller) if caller else None
        decision = dataclasses.asdict(
            iam.authorize(
                bearer(authorization),
                caller_token,
                body.operation,
                body.target,
                body.owner,
                body.owner_rule,
            ),
        )
        response.headers.update({header: str(decision[key]) for key, header in VERDICT_HEADERS.items()})
        return decision

    @app.get("/workloads/delegable")
    async def delegable(
        operation: str,
        authorization: Auth = None,
        caller: Annotated[str | None, Header(alias=CALLER_HEADER)] = None,
    ) -> dict[str, list[str]]:
        return iam.delegable(bearer(authorization), bearer(caller) if caller else None, operation)

    @app.post("/workloads", status_code=201)
    async def issue_workload(
        body: WorkloadBody,
        key: Key,
        authorization: Auth = None,
        caller: Annotated[str | None, Header(alias=CALLER_HEADER)] = None,
    ) -> dict[str, Any]:
        workload = iam.issue_workload(
            bearer(authorization),
            bearer(caller) if caller else None,
            body.operation,
            body.reference,
            body.purpose,
            body.grants,
            body.ttl,
            body.credentials,
            key,
            body.name,
        )
        # Signed after the audited issue, so no badge reaches the audit log. A retry gets a new one.
        return {**dataclasses.asdict(workload), "badge": iam.badge(workload.principal) if badges else None}

    @app.post("/contracts")
    async def stage_contract(body: StageBody, authorization: Auth = None) -> ContractChange:
        return iam.stage_contract(bearer(authorization), body.manifest, body.deployment)

    @app.post("/contracts/{resource}/{deployment}/activate")
    async def activate_contract(
        resource: Resource,
        deployment: Deployment,
        authorization: Auth = None,
    ) -> dict[str, str]:
        iam.activate_contract(bearer(authorization), resource, deployment)
        return {"resource": resource, "deployment": deployment, "state": "active"}

    @app.post("/contracts/{resource}/{deployment}/discard")
    async def discard_contract(
        resource: Resource,
        deployment: Deployment,
        authorization: Auth = None,
    ) -> dict[str, str]:
        iam.discard_contract(bearer(authorization), resource, deployment)
        return {"resource": resource, "deployment": deployment, "state": "discarded"}

    @app.post("/credentials/renew")
    async def renew(body: RenewBody, authorization: Auth = None) -> dict[str, Any]:
        return iam.renew_credential(bearer(authorization), body.credential)

    @app.post("/teams/{team}/members")
    async def add_member(team: str, body: MemberBody, key: Key, authorization: Auth = None) -> dict[str, Any]:
        return iam.add_team_member(
            bearer(authorization),
            team,
            body.principal,
            body.role,
            body.authority,
            key,
        )

    @app.delete("/teams/{team}/members/{principal}")
    async def remove_member(
        team: str,
        principal: str,
        key: Key,
        authorization: Auth = None,
    ) -> dict[str, Any]:
        return iam.remove_team_member(bearer(authorization), team, principal, key)

    @app.post("/principals/{principal}/disable")
    async def disable(principal: str, key: Key, authorization: Auth = None) -> dict[str, Any]:
        return iam.disable_principal_as(bearer(authorization), principal, key)

    @app.get("/whoami")
    async def whoami(audience: str, authorization: Auth = None) -> dict[str, str]:
        return {"principal": iam.identify(bearer(authorization), audience)}

    @app.post("/names", status_code=201)
    async def name(body: NameBody, key: Key, authorization: Auth = None) -> dict[str, str]:
        return iam.name_principal(bearer(authorization), body.principal, body.name, key)

    @app.get("/names/{principal}")
    async def name_of(principal: str, authorization: Auth = None) -> dict[str, str | None]:
        return {"principal": principal, "name": iam.name_of(bearer(authorization), principal)}

    @app.get("/access")
    async def access(authorization: Auth = None) -> dict[str, list[str]]:
        return iam.effective_access(bearer(authorization))

    @app.get("/grants")
    async def grants(resource: str, authorization: Auth = None) -> dict[str, list[str]]:
        return iam.grants_for(bearer(authorization), resource)

    @app.get("/catalog/{resource}")
    async def catalog(resource: str, authorization: Auth = None) -> list[str]:
        iam.authenticate(bearer(authorization))  # any credential that manages IAM may read the catalog
        try:
            return iam.requestable(resource)
        except Invalid:
            return []  # an unknown resource looks like one with nothing requestable

    @app.post("/requests", status_code=201)
    async def submit(
        body: SubmitBody,
        key: Key,
        authorization: Auth = None,
    ) -> dict[str, Any]:
        return iam.submit_request(
            bearer(authorization),
            body.resource,
            body.permissions,
            body.reason,
            body.until,
            key,
        )

    @app.get("/inbox")
    async def inbox(authorization: Auth = None) -> list[InboxItem]:
        return iam.inbox(bearer(authorization))

    @app.get("/requests")
    async def my_requests(authorization: Auth = None) -> list[dict[str, Any]]:
        return iam.my_requests(bearer(authorization))

    @app.get("/requests/{request_id}")
    async def one_request(request_id: str, authorization: Auth = None) -> dict[str, Any]:
        return iam.get_request(bearer(authorization), request_id)

    @app.get("/queue/{resource}")
    async def queue(resource: str, authorization: Auth = None) -> list[dict[str, Any]]:
        return iam.owner_queue(bearer(authorization), resource)

    @app.post("/requests/{request_id}/decision")
    async def decide(
        request_id: str,
        body: DecideBody,
        key: Key,
        authorization: Auth = None,
    ) -> dict[str, Any]:
        return iam.decide(
            bearer(authorization),
            request_id,
            approve=body.approve,
            key=key,
            permissions=body.permissions,
            until=body.until,
            reason=body.reason,
        )

    @app.post("/grants")
    async def grant(
        body: GrantBody,
        key: Key,
        authorization: Auth = None,
    ) -> dict[str, Any]:
        return iam.grant(
            bearer(authorization),
            body.principal,
            body.resource,
            body.permissions,
            body.until,
            key,
        )

    @app.post("/grants/revoke")
    async def revoke(
        body: RevokeBody,
        key: Key,
        authorization: Auth = None,
    ) -> dict[str, Any]:
        return iam.revoke(bearer(authorization), body.principal, body.resource, body.permissions, key)

    return app
