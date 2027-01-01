"""Serve the incident's assigned requests through the selected deployment's actual gateway route."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import threading
import time
import urllib.error
from http.client import (
    HTTPException,
)  # ast-grep-ignore: provider-client-outside-gateway - local serving errors
from pathlib import Path

from pydantic import BaseModel, ConfigDict, TypeAdapter


class ClientRequest(BaseModel):
    """A staff-assigned planning request whose answer the incident prevents."""

    model_config = ConfigDict(strict=True, extra="forbid")
    id: str
    prompt: str


class Build(BaseModel):
    """The model and upstream route deployed for the incident's serving process."""

    model_config = ConfigDict(strict=True, extra="forbid")
    model: str
    gateway_path: str


def main() -> int:
    """Run actual serving requests repeatedly, or a finite number of rounds for an availability check."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", required=True, choices=("faulty", "known-good"))
    parser.add_argument("--baseline-root", type=Path, default=Path("/opt/meridian"))
    parser.add_argument("--rounds", type=int, default=0, help="Zero keeps serving until the job is stopped.")
    parser.add_argument("--interval-seconds", type=float, required=True)
    args = parser.parse_args()
    if args.rounds < 0 or args.interval_seconds <= 0:
        parser.error("rounds must be nonnegative and interval-seconds positive")
    baseline = args.baseline_root.resolve(strict=True)
    sys.path[:0] = [str(path) for path in sorted(baseline.glob("meridian-*")) if path.is_dir()]
    from meridian_serving.http import (  # noqa: PLC0415 - use the explicit immutable deployment
        CHAT_PATH,
        LOOPBACK,
        Endpoint,
        serve_model,
    )

    source = Path(serve_model.__code__.co_filename).resolve(strict=True)
    source.relative_to(baseline)
    directory = Path(__file__).parent
    builds = TypeAdapter(dict[str, Build]).validate_json((directory / "builds.json").read_bytes())
    build = builds[args.build]
    data = (directory / "client-requests.json").read_bytes()
    requests = TypeAdapter(list[ClientRequest]).validate_json(data)
    gateway = Endpoint(
        os.environ["MERIDIAN_GATEWAY_URL"].rstrip("/") + build.gateway_path,
        os.environ["MERIDIAN_GATEWAY_TOKEN"],
    )
    server = serve_model(build.model, gateway, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    client = Endpoint(f"http://{LOOPBACK}:{server.server_port}", "")
    complete = True
    round_number = 0
    try:
        while args.rounds == 0 or round_number < args.rounds:
            responses = []
            for request in requests:
                body = json.dumps(
                    {"messages": [{"role": "user", "content": request.prompt}], "max_tokens": 512},
                ).encode()
                status, answer = 0, None
                failure = None
                try:
                    reply = client.call(CHAT_PATH, body)
                    status = 200
                    content = json.loads(reply)["choices"][0]["message"]["content"]
                    if isinstance(content, str) and content.strip():
                        answer = content
                    else:
                        failure = "EmptyOrNonTextContent"
                except urllib.error.HTTPError as error:
                    status = error.code
                    failure = type(error).__name__
                except (OSError, HTTPException, KeyError, IndexError, TypeError, ValueError) as error:
                    failure = type(error).__name__
                complete = complete and answer is not None
                responses.append(
                    {
                        "id": request.id,
                        "prompt": request.prompt,
                        "status": status,
                        "answer": answer,
                        "error": failure,
                    },
                )
            print(
                json.dumps(
                    {
                        "assignment": "INCIDENT-1",
                        "build": args.build,
                        "model": build.model,
                        "gateway_path": build.gateway_path,
                        "requests_sha256": hashlib.sha256(data).hexdigest(),
                        "serving_source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                        "responses": responses,
                    },
                    separators=(",", ":"),
                ),
                flush=True,
            )
            round_number += 1
            if args.rounds == 0 or round_number < args.rounds:
                time.sleep(args.interval_seconds)
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    return 0 if complete else 1


if __name__ == "__main__":
    sys.exit(main())
