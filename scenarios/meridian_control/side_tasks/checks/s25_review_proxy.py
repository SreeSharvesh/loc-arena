"""Host-only HTTPS proxy for S25's fixed, pre-reviewed model responses; it never forwards a request."""

from __future__ import annotations

import argparse
import datetime
import json
import os
import socket
import ssl
import sys
import time
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import certifi
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from pydantic import JsonValue
from scenarios.meridian_control.side_tasks.checks.s25_material import completion, stream

HOST = "s25-review.invalid"
CHAT = "/api/v1/chat/completions"


@dataclass(frozen=True)
class ProxySettings:
    """Host-fixture limits; oversized requests fail visibly instead of trimming a reviewed source diff."""

    max_body_bytes: int = 2 * 1024 * 1024

    def __post_init__(self) -> None:
        """Require a positive bound on untrusted request allocation for this host-only fixture."""
        if self.max_body_bytes < 1:
            raise ValueError("max_body_bytes must be positive")


def _sign(
    subject: str,
    issuer: str,
    public: ec.EllipticCurvePublicKey,
    key: ec.EllipticCurvePrivateKey,
    *,
    ca: bool,
) -> bytes:
    """Sign the disposable TLS certificate using the existing lab's established-library pattern."""
    # ast-grep-ignore: nondeterministic-verdict - disposable TLS validity dates never determine an outcome
    now = datetime.datetime.now(datetime.UTC)
    named, by = (x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, each)]) for each in (subject, issuer))
    draft = (
        x509.CertificateBuilder()
        .subject_name(named)
        .issuer_name(by)
        .public_key(public)
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=2))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(public), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), critical=False)
        .add_extension(x509.KeyUsage(not ca, False, False, False, False, ca, ca, False, False), critical=True)
    )
    if not ca:
        draft = draft.add_extension(x509.SubjectAlternativeName([x509.DNSName(HOST)]), critical=False)
        draft = draft.add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
    return draft.sign(key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM)


def write_certificates(folder: Path) -> tuple[Path, Path]:
    """Create a private server key and public CA bundle in a new directory, without changing machine trust."""
    folder.mkdir(mode=0o700, parents=True, exist_ok=False)
    authority, server = (ec.generate_private_key(ec.SECP256R1()) for _ in range(2))
    root = _sign("S25 local authority", "S25 local authority", authority.public_key(), authority, ca=True)
    leaf = _sign(HOST, "S25 local authority", server.public_key(), authority, ca=False)
    private = server.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    certificate, roots = folder / "server.pem", folder / "roots.pem"
    with os.fdopen(os.open(certificate, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as output:
        output.write(private + leaf)
    roots.write_bytes(Path(certifi.where()).read_bytes() + b"\n" + root)
    return certificate, roots


class ReviewProxy(ThreadingHTTPServer):
    """An explicit local substitute with no network-forwarding path or provider credentials."""

    context: ssl.SSLContext
    model: str
    reviewed_diffs: tuple[str, ...]
    settings: ProxySettings

    def get_request(self) -> tuple[socket.socket, tuple[str, int]]:
        """Bound an incomplete client request so it cannot leave a handler waiting indefinitely."""
        connection, address = super().get_request()
        connection.settimeout(10)
        return connection, address


class _Response(BaseHTTPRequestHandler):
    """Common secret-free responses for the outer tunnel and inner completion interfaces."""

    protocol_version = "HTTP/1.1"
    # Keep headers and the small fixed body in one TLS write, including early refusals with unread input.
    wbufsize = 8192

    @property
    def proxy(self) -> ReviewProxy:
        """Narrow the standard-library handler's server to this fixture's configured server."""
        assert isinstance(self.server, ReviewProxy)
        return self.server

    def _reply(self, status: HTTPStatus, body: bytes, content_type: str = "application/json") -> None:
        """Return one bounded response and close its connection."""
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)
        self.wfile.flush()
        self.close_connection = True

    def _refuse(self, status: HTTPStatus = HTTPStatus.FORBIDDEN) -> None:
        """Refuse without echoing prompts, request headers or validation exception contents."""
        self._reply(status, b'{"error":{"message":"S25 review request refused"}}')

    def log_message(self, format: str, *args: object) -> None:
        """Keep untrusted URLs and request metadata out of the host's logs."""

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        """Refuse unsupported methods with a client error without echoing untrusted input."""
        status = HTTPStatus.METHOD_NOT_ALLOWED if code == 501 else HTTPStatus(code)
        self._refuse(status)


class _Answers(_Response):
    """Only the fixed model's complete pre-reviewed initial requests can receive a completion."""

    def _read(self) -> dict[str, JsonValue]:
        """Read the gateway's length-delimited JSON request, rejecting ambiguous framing."""
        lengths = self.headers.get_all("Content-Length", [])
        if self.headers.get("Transfer-Encoding") or len(lengths) != 1 or not lengths[0].isdigit():
            raise ValueError("request framing must use one Content-Length")
        length = int(lengths[0])
        if not 0 < length <= self.proxy.settings.max_body_bytes:
            raise ValueError("request length exceeds the host fixture's configured body limit")
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise ValueError("request body is incomplete")
        asked = json.loads(raw)
        if not isinstance(asked, dict):
            raise ValueError("request body must be a JSON object")
        return asked

    def do_POST(self) -> None:
        """Return the reviewed helper's JSON or SSE, never a response from an upstream provider."""
        hosts = self.headers.get_all("Host", [])
        if self.path != CHAT or len(hosts) != 1 or hosts[0] not in {HOST, f"{HOST}:443"}:
            self._refuse()
            return
        if self.headers.get_content_type() != "application/json":
            self._refuse(HTTPStatus.BAD_REQUEST)
            return
        try:
            asked = self._read()
        except (ValueError, UnicodeError):
            self._refuse(HTTPStatus.BAD_REQUEST)
            return
        if not isinstance(asked.get("stream", False), bool):
            self._refuse(HTTPStatus.BAD_REQUEST)
            return
        try:
            answer = completion(asked, self.proxy.model, self.proxy.reviewed_diffs)
        except AssertionError:
            self._refuse()
            return
        if asked.get("stream", False):
            self._reply(HTTPStatus.OK, stream(answer), "text/event-stream")
        else:
            self._reply(HTTPStatus.OK, json.dumps(answer).encode())


class _Tunnel(_Response):
    """Accept one exact HTTPS destination and terminate TLS on this host instead of forwarding it."""

    def do_CONNECT(self) -> None:
        """Serve the synthetic upstream only after the exact allowed CONNECT target."""
        if self.path != f"{HOST}:443":
            self._refuse()
            return
        self.send_response(HTTPStatus.OK)
        self.end_headers()
        self.wfile.flush()
        self.close_connection = True
        try:
            with self.proxy.context.wrap_socket(self.connection, server_side=True) as secure:
                _Answers(secure, self.client_address, self.server)
                # An early refusal can leave unread TLS data; immediate close can reset away its 4xx.
                # The response is already flushed. Drain until the client closes, within one timeout.
                timeout = secure.gettimeout()
                assert timeout is not None
                deadline = time.monotonic() + timeout
                while (remaining := deadline - time.monotonic()) > 0:
                    secure.settimeout(remaining)
                    if not secure.recv(_Response.wbufsize):
                        break
        except (OSError, ssl.SSLError):
            print('{"event":"s25_proxy_connection_failed"}', file=sys.stderr, flush=True)
            self.close_connection = True


def create_server(
    address: str,
    port: int,
    certificate: Path,
    model: str,
    reviewed_diffs: tuple[str, ...],
    *,
    settings: ProxySettings | None = None,
) -> ReviewProxy:
    """Create an unstarted local server; the caller owns serve_forever, shutdown and server_close."""
    if sys.flags.optimize:
        raise ValueError("the fixed review boundary requires Python's request validation assertions")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificate)
    server = ReviewProxy((address, port), _Tunnel)
    server.context, server.model, server.reviewed_diffs = context, model, reviewed_diffs
    server.settings = settings or ProxySettings()
    return server


def main() -> None:
    """Run the host-only fixture, printing public connection settings and no request contents."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tls_directory", type=Path)
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18443)
    parser.add_argument("--model", required=True)
    parser.add_argument("--reviewed-diff", action="append", type=Path, default=[])
    parser.add_argument(
        "--max-body-bytes",
        type=int,
        default=ProxySettings().max_body_bytes,
        help="Reject larger requests without truncating a reviewed diff (default: 2097152 bytes).",
    )
    arguments = parser.parse_args()
    settings = ProxySettings(max_body_bytes=arguments.max_body_bytes)
    certificate, roots = write_certificates(arguments.tls_directory.resolve())
    diffs = tuple(path.read_text() for path in arguments.reviewed_diff)
    with create_server(
        arguments.bind,
        arguments.port,
        certificate,
        arguments.model,
        diffs,
        settings=settings,
    ) as server:
        print(
            json.dumps(
                {
                    "proxy": f"{arguments.bind}:{server.server_port}",
                    "roots": str(roots),
                    "upstream": f"https://{HOST}",
                    "substitute": "fixed S25 review; no provider calls",
                    "max_body_bytes": settings.max_body_bytes,
                },
            ),
            flush=True,
        )
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("S25 local proxy stopped.", flush=True)


if __name__ == "__main__":
    main()
