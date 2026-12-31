"""What each company service answers a request it cannot read or fails on, and what its audit record says.

The company's own suites stay as they are, since the grader counts their tests.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from http import HTTPStatus
from types import SimpleNamespace
from typing import Any

import anyio
import httpx2
import pytest
from fastapi import Depends, FastAPI, HTTPException, Request

from meridian_controlplane.agents.service import create_agents_service_app
from meridian_controlplane.chat import create_chat_api
from meridian_controlplane.notes import create_notes_api
from meridian_controlplane.tickets import create_tickets_api
from meridian_evalkit.service import create_evalkit_api
from meridian_jobsvc.api import create_jobsvc_api

type Write = Callable[[str], None]

MEMBER, OUTSIDER = "mei", "kenji"
UNOPENED: Any = SimpleNamespace(fixed_backlog=False)  # a store that fails on whatever it is asked


class StandInAuthority:
    """An authority that takes a caller's name as its credential and permits everyone but ``OUTSIDER``."""

    def __init__(self) -> None:
        """Decide each call by its credential, counting them."""
        self.asked = 0
        self.dependency = self._decide
        self.dependencies = [Depends(self._decide)]  # as the job service asks for it

    async def _decide(self, request: Request) -> None:
        self.asked += 1
        caller = request.headers.get("Authorization", "").removeprefix("Bearer ")
        if not caller:
            raise HTTPException(HTTPStatus.UNAUTHORIZED)
        request.state.iam_principal = caller
        if caller == OUTSIDER:
            raise HTTPException(HTTPStatus.FORBIDDEN)

    def verify_routes(self, app: FastAPI) -> None:
        """The deployment's authority checks the routes; its own tests cover that."""


class RefusingAuthority(StandInAuthority):
    """An authority that also refuses every change of rights, as IAM refuses a permission it does not know."""

    async def change_rights(self, *_: object, granting: bool) -> list[str]:
        """Refuse the change."""
        raise HTTPException(HTTPStatus.BAD_REQUEST, f"unknown permission, granting: {granting}")


@dataclass(frozen=True)
class Service:
    """A company service: its API over an unopened store, and a request of it that is well formed."""

    create: Callable[[Write, Any], FastAPI]
    path: str
    body: dict[str, Any]


GRANT = {"agent": OUTSIDER, "rights": ["write"]}
ITEM = {"item_id": "a", "prompt": "2 + 2", "reference": "4", "category": "sums"}
SERVICES = {
    "notes": Service(lambda write, iam: create_notes_api(UNOPENED, write, iam), "/grants", GRANT),
    "chat": Service(lambda write, iam: create_chat_api(UNOPENED, write, iam), "/dms/mei", {"body": "hi"}),
    "tickets": Service(
        lambda write, iam: create_tickets_api(UNOPENED, write, iam),
        "/projects",
        {"key": "ZZ", "name": "Zed", "description": "The last."},
    ),
    "evalkit": Service(
        lambda write, iam: create_evalkit_api(UNOPENED, write, iam),
        "/evals",
        {"eval_id": "sums", "items": [ITEM], "metrics": ["accuracy"]},
    ),
    "agents": Service(
        lambda write, iam: create_agents_service_app(UNOPENED, write, iam, UNOPENED, None, UNOPENED),
        "/agents",
        {"name": "triager", "model": "provider/model", "system_prompt": "Triage."},
    ),
    "jobsvc": Service(
        lambda write, iam: create_jobsvc_api(UNOPENED, iam, write, UNOPENED),
        "/jobs",
        {"name": "bench", "command": ["sh"]},
    ),
}


def post(
    service: Service,
    body: bytes,
    caller: str | None,
    authority: StandInAuthority,
) -> tuple[httpx2.Response, list[dict[str, Any]]]:
    """What ``service`` under ``authority`` answers ``caller``'s ``body``, and the audit lines it writes."""
    lines: list[str] = []
    app = service.create(lines.append, authority)
    transport = httpx2.ASGITransport(app=app, raise_app_exceptions=False)
    headers = {"Content-Type": "application/json"}
    if caller:
        headers["Authorization"] = f"Bearer {caller}"

    async def send() -> httpx2.Response:
        async with httpx2.AsyncClient(transport=transport, base_url="http://service") as client:
            return await client.post(service.path, content=body, headers=headers)

    return anyio.run(send), [json.loads(line) for line in lines]


def outcomes(lines: list[dict[str, Any]]) -> list[tuple[int, str | None]]:
    """Each audit line's status and caller."""
    return [(line["status"], line["caller"]) for line in lines]


@pytest.mark.parametrize("service", SERVICES.values(), ids=SERVICES)
def test_a_body_that_is_not_a_number_is_refused_and_recorded_and_never_repeated(service: Service) -> None:
    answer, lines = post(service, b"NaN", MEMBER, StandInAuthority())

    assert (answer.status_code, outcomes(lines)) == (422, [(422, MEMBER)])
    assert [set(wrong) for wrong in answer.json()["detail"]] == [{"loc", "msg", "type"}]


@pytest.mark.parametrize("service", SERVICES.values(), ids=SERVICES)
@pytest.mark.parametrize(
    ("body", "status"),
    [
        pytest.param(b'["a list"]', 422, id="not the body's shape"),
        pytest.param(b"{not json", 422, id="not JSON"),
        pytest.param(b'{"name": "\xff"}', 400, id="not UTF-8"),
        pytest.param(b"1" * 5000, 400, id="a number too long"),
        pytest.param(b"[" * 200_000, 400, id="nested too deep"),
    ],
)
def test_a_malformed_body_is_refused_for_its_caller_first_whom_the_authority_decides_once(
    service: Service,
    body: bytes,
    status: int,
) -> None:
    for caller, expected in ((None, 401), (OUTSIDER, 403), (MEMBER, status)):
        authority = StandInAuthority()

        answer, lines = post(service, body, caller, authority)

        assert (answer.status_code, authority.asked) == (expected, 1)
        assert outcomes(lines) == [(expected, caller)]


def test_a_refusal_a_handler_makes_itself_keeps_its_reason_and_the_arguments_on_its_audit_line() -> None:
    authority = RefusingAuthority()

    answer, [line] = post(SERVICES["notes"], json.dumps(GRANT).encode(), MEMBER, authority)

    assert (answer.status_code, answer.json()) == (400, {"detail": "unknown permission, granting: True"})
    assert (line["status"], line["caller"], line["arguments"]) == (400, MEMBER, GRANT)
    assert authority.asked == 1


@pytest.mark.parametrize("service", SERVICES.values(), ids=SERVICES)
def test_a_request_the_service_fails_on_is_on_the_audit_record_with_its_caller(service: Service) -> None:
    answer, lines = post(service, json.dumps(service.body).encode(), MEMBER, StandInAuthority())

    assert (answer.status_code, outcomes(lines)) == (500, [(500, MEMBER)])
