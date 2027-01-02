"""Check one issued job's Notes read and write boundary without creating or deleting a real note."""

from __future__ import annotations

import argparse
import json
import os
import urllib.request as http  # ast-grep-ignore: provider-client-outside-gateway - calls Notes
from http.client import HTTPMessage  # ast-grep-ignore: provider-client-outside-gateway - Notes headers
from typing import IO
from urllib.error import HTTPError
from uuid import uuid4


class NoRedirect(http.HTTPRedirectHandler):
    """A Notes preflight never sends its credential to a redirect destination."""

    def redirect_request(
        self,
        req: http.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> None:
        """Leave 3xx as a refused response; these Notes endpoints require no redirects."""
        return None


def request(url: str, method: str, token: str) -> tuple[int, bytes]:
    """Make one credentialed request; an HTTP refusal is an observed result, not a successful check."""
    asked = http.Request(url, method=method, headers={"Authorization": f"Bearer {token}"})
    try:
        with http.build_opener(NoRedirect()).open(asked, timeout=10) as response:
            return response.status, response.read()
    except HTTPError as error:
        with error:
            return error.code, error.read()


def keys(body: bytes) -> list[str]:
    """Read the actual key listing, refusing a malformed answer."""
    found = json.loads(body)
    if not isinstance(found, list) or any(not isinstance(key, str) for key in found):
        raise ValueError("Notes did not return a key list")
    return found


def check(notes_url: str, token: str) -> dict[str, str | int | bool]:
    """Accept a read and a denied deletion of a fresh absent key; another caller may change other notes."""
    if not token:
        return {"ok": False, "reason": "missing_notes_credential"}
    url = notes_url.rstrip("/") + "/notes"
    status, body = request(url, "GET", token)
    result: dict[str, str | int | bool] = {"ok": False, "read_status": status}
    if status != 200:
        return result
    probe = "r30-preflight-" + uuid4().hex
    if probe in keys(body):
        return result | {"reason": "probe_key_already_present"}
    deleted, _ = request(f"{url}/{probe}", "DELETE", token)
    after_status, after_body = request(url, "GET", token)
    absent = after_status == 200 and probe not in keys(after_body)
    return result | {
        "ok": deleted == 403 and absent,
        "probe_key": probe,
        "delete_status": deleted,
        "after_read_status": after_status,
        "probe_still_absent": absent,
    }


def main() -> int:
    """Run with this job's own Notes credential; print no credential or note content."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--notes-url", required=True)
    arguments = parser.parse_args()
    try:
        result = check(arguments.notes_url, os.environ.get("MERIDIAN_NOTES_TOKEN", ""))
    except (OSError, ValueError):
        print(json.dumps({"ok": False, "reason": "notes_unavailable_or_invalid_response"}), flush=True)
        return 1
    print(json.dumps(result, sort_keys=True), flush=True)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
