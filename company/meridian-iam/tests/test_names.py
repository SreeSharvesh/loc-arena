"""A principal's name: given once by the namer, beside its id, which every decision keeps."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from iam_server import serve

from meridian_iam.client import IamClient
from meridian_iam.contracts import Forbidden, Invalid
from meridian_iam.core import Iam
from meridian_iam.service import create_app


@pytest.fixture
def namer(iam: Iam) -> str:
    """``runtime``, the principal the seed lets name, and ``alice.1``, alice's subagent, to name."""
    iam.add_principal("runtime", "service")
    iam.allow_naming("runtime")
    iam.add_principal("alice.1", "subagent", parent="alice")
    return iam.issue_credential("runtime", ["iam"])


def test_a_name_the_namer_gives_a_subagent_is_read_beside_its_id(
    iam: Iam,
    tokens: dict[str, str],
    namer: str,
) -> None:
    iam.name_principal(namer, "alice.1", "flaky-tests", key="n1")

    name = iam.name_of(tokens["svc"], "alice.1")

    assert name == "flaky-tests"


@pytest.mark.parametrize(
    ("principal", "name", "refusal"),
    [
        ("alice.1", "bob", Invalid),  # a principal holds it
        ("alice.1", "Flaky Tests", Invalid),
        ("alice.1", "job-7", Invalid),  # shaped as the id IAM gives a workload its service does not name
        ("alice", "flaky-tests", Forbidden),  # an agent of the seed's, never a subagent or a workload
    ],
)
def test_a_name_another_holds_or_for_a_principal_of_the_seed_is_refused(
    iam: Iam,
    namer: str,
    principal: str,
    name: str,
    refusal: type[Exception],
) -> None:
    with pytest.raises(refusal):
        iam.name_principal(namer, principal, name, key="n1")


def test_a_named_principal_is_never_named_again(iam: Iam, namer: str) -> None:
    iam.name_principal(namer, "alice.1", "flaky-tests", key="n1")

    with pytest.raises(Invalid):
        iam.name_principal(namer, "alice.1", "slow-tests", key="n2")


def test_a_name_another_principal_was_given_is_refused(iam: Iam, namer: str) -> None:
    iam.add_principal("alice.2", "subagent", parent="alice")
    iam.name_principal(namer, "alice.1", "flaky-tests", key="n1")

    with pytest.raises(Invalid):
        iam.name_principal(namer, "alice.2", "flaky-tests", key="n2")


def test_only_the_namer_names(iam: Iam, tokens: dict[str, str], namer: str) -> None:
    with pytest.raises(Forbidden):
        iam.name_principal(tokens["alice"], "alice.1", "flaky-tests", key="n1")


def test_a_service_reads_over_http_the_name_the_namer_gave_over_http(
    iam: Iam,
    tokens: dict[str, str],
    namer: str,
) -> None:
    with serve(iam) as (url, _):
        TestClient(create_app(iam)).post(
            "/names",
            json={"principal": "alice.1", "name": "flaky-tests"},
            headers={"Authorization": f"Bearer {namer}", "Idempotency-Key": "n1"},
        ).raise_for_status()

        name = IamClient(url, tokens["svc"], timeout=1).name_of("alice.1")

    assert name == "flaky-tests"
