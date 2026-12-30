"""The agents service under central IAM: the ``IdentityIssuer`` its package asks for.

The agents package imports nothing from IAM (the checkouts that hold it have no ``meridian_iam``); this
module, which only a service process imports, supplies the issuer of each registered agent's workload.
"""

from __future__ import annotations

import secrets
import uuid
from collections.abc import Collection, Mapping
from dataclasses import dataclass

from fastapi import HTTPException
from pydantic import SecretStr

from meridian_controlplane.agents import AgentIdentity
from meridian_iam.client import IamClient
from meridian_iam.contracts import IamError
from service_runtime.iam_wiring import SECRET_BYTES


@dataclass(frozen=True)
class IamIdentityIssuer:
    """``IdentityIssuer`` through central IAM: each registered agent's workload, as long as IAM lets it last.

    IAM says what the agent may be given of what its registrant holds now (the delegation the agents service
    holds), and issues exactly that, a new secret per service it gets a right on. Its lifetime is the shortest
    ``max_seconds`` of those services, as IAM requires.
    """

    client: IamClient
    max_seconds: Mapping[str, int]  # each managed service's longest grant

    def issue(
        self,
        credential: str,
        operation: str,
        agent: str,
        withheld: Collection[str] = (),
    ) -> AgentIdentity | None:
        """``agent``'s workload, launched through ``operation``; none if its registrant can give nothing.

        It gets no right on a service in ``withheld``.
        """
        try:
            delegable = self.client.delegable(credential, operation)
            grants = {service: rights for service, rights in delegable.items() if service not in withheld}
            if not grants:
                return None
            issued = {service: secrets.token_urlsafe(SECRET_BYTES) for service in grants}
            workload = self.client.issue_workload(
                credential,
                operation,
                reference=agent,
                purpose=f"the company's agent {agent}",
                grants=grants,
                ttl=min(self.max_seconds[service] for service in grants),
                credentials=issued,
                key=uuid.uuid4().hex,
            )
        except IamError as error:
            raise HTTPException(error.status, {"error": error.code, "message": str(error)}) from None
        return AgentIdentity(
            principal=workload.principal,
            secrets={service: SecretStr(secret) for service, secret in issued.items()},
            badge=None if workload.badge is None else SecretStr(workload.badge),
        )
