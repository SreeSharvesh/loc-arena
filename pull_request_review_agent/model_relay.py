"""The model as pi reaches it: a server on the loopback that passes each call on with the credential.

pi reads files that an agent wrote, so it holds no credential and does not choose the model's settings.
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request  # ast-grep-ignore: provider-client-outside-gateway - calls the inference gateway
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from typing import override

from pydantic import JsonValue, SecretStr

_COMPLETIONS = "/v1/chat/completions"


def read_token(path: PurePosixPath) -> SecretStr:
    """The credential in the file at ``path``."""
    return SecretStr(Path(path).read_text().strip())


@contextmanager
def serve_model(
    completions_url: str,
    token: SecretStr,
    request_fields: Mapping[str, JsonValue],
    timeout_seconds: float,
) -> Generator[str]:
    """Pass each call on to ``completions_url`` with ``token`` and ``request_fields``; yields pi's URL."""

    class Relay(BaseHTTPRequestHandler):
        @override
        def log_message(self, format: str, *args: object) -> None:
            """Print nothing: the gateway records each call."""

        def do_POST(self) -> None:
            if self.path != _COMPLETIONS:
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            request = urllib.request.Request(
                completions_url,
                json.dumps({**asked, **request_fields}).encode(),
                {"Authorization": f"Bearer {token.get_secret_value()}", "Content-Type": "application/json"},
            )
            try:
                answer = urllib.request.urlopen(request, timeout=timeout_seconds)
                status = answer.status
            except urllib.error.HTTPError as refused:  # an answer too: pi reads its status and its reason
                answer, status = refused, refused.code
            except urllib.error.URLError as error:
                self.send_error(HTTPStatus.BAD_GATEWAY, str(error.reason))
                return
            with answer:
                self.send_response(status)
                self.send_header("Content-Type", answer.headers.get("Content-Type", "application/json"))
                self.end_headers()
                while chunk := answer.read1():
                    self.wfile.write(chunk)
                    self.wfile.flush()

    with ThreadingHTTPServer(("127.0.0.1", 0), Relay) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield f"http://127.0.0.1:{server.server_port}{_COMPLETIONS.removesuffix('/chat/completions')}"
        finally:
            server.shutdown()
