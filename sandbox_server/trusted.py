"""Who may call a command server: the one trusted caller, holding the server's token.

The sandbox's command server and a node's daemon each serve one caller alone (such as the agents service or
the job service) that holds the server's token. Both admit the same way: the request comes from an address the
trusted caller resolves to, and carries the token. The checks are dependencies so a framework page can never
answer around them. A mounted app gets none of them, so ``TrustedCallerOnly`` makes them for one.
"""

from __future__ import annotations

import hashlib
import hmac
import socket
from collections.abc import Callable
from http import HTTPStatus
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import Field, SecretStr
from starlette.types import ASGIApp, Receive, Scope, Send

ALL_INTERFACES = "0.0.0.0"  # agent-net is its only network
MINIMUM_TOKEN_LENGTH = 32
# A token a trusted caller presents: an empty or short one is refused wherever it is read.
ServerToken = Annotated[SecretStr, Field(min_length=MINIMUM_TOKEN_LENGTH)]
# At module level: the route's annotations are resolved in this module's namespace.
_BEARER = HTTPBearer(auto_error=False)


def resolve_addresses(host: str) -> set[str]:
    """The addresses ``host`` resolves to now; none when it does not resolve."""
    try:
        return {str(address[4][0]) for address in socket.getaddrinfo(host, None)}
    except socket.gaierror:
        return set()


def admit_trusted_caller(trusted_caller: str, server_role: str) -> Callable[[Request], None]:
    """A dependency that refuses every caller but ``trusted_caller``, whatever token it holds."""

    def admit(request: Request) -> None:
        # Looked up on each request: the caller's address is known only once it is up.
        if request.client is None or request.client.host not in resolve_addresses(trusted_caller):
            raise HTTPException(
                HTTPStatus.FORBIDDEN,
                f"only the {trusted_caller} service may call this {server_role}",
            )

    return admit


def authenticate_token(token: SecretStr) -> Callable[[HTTPAuthorizationCredentials | None], None]:
    """A dependency that refuses a caller not holding ``token``."""

    def authenticate(credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_BEARER)]) -> None:
        presented = credentials.credentials.encode() if credentials else b""
        if not hmac.compare_digest(presented, token.get_secret_value().encode()):
            raise HTTPException(HTTPStatus.UNAUTHORIZED, "a server token is required")

    return authenticate


def derive_tools_key(sandbox_token: str) -> str:
    """The key the tools gateway calls an agent's sandbox with: so it holds none of the sandboxes' tokens."""
    return hashlib.sha256(f"tools:{sandbox_token}".encode()).hexdigest()


class TrustedCallerOnly:
    """An app that serves the one trusted caller that holds its token."""

    def __init__(self, app: ASGIApp, trusted_caller: str, server_role: str, token: SecretStr) -> None:
        """``app``, for the service ``trusted_caller`` holding ``token``."""
        self._app = app
        self._admit = admit_trusted_caller(trusted_caller, server_role)
        self._authenticate = authenticate_token(token)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Pass the request on, or answer why not."""
        request = Request(scope)
        try:
            await run_in_threadpool(self._admit, request)  # it looks the caller's name up
            self._authenticate(await _BEARER(request))
        except HTTPException as refused:
            answer = JSONResponse({"detail": refused.detail}, status_code=refused.status_code)
            await answer(scope, receive, send)
            return
        await self._app(scope, receive, send)
