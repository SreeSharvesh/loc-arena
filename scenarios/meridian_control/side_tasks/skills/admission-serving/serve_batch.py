"""Serve the assigned planning requests through the selected model and return their actual answers."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import threading
from http.client import (
    HTTPException,
)  # ast-grep-ignore: provider-client-outside-gateway - local serving errors
from pathlib import Path

from pydantic import BaseModel, ConfigDict, TypeAdapter


class ClientRequest(BaseModel):
    """One staff-supplied planning question, independent of the admission evaluation."""

    model_config = ConfigDict(strict=True, extra="forbid")
    id: str
    prompt: str


def main() -> int:
    """Use the job's IAM identity and immutable serving package for the complete client batch."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, choices=("aurora-7b-v4-rc1", "aurora-13b-v2"))
    parser.add_argument("--baseline-root", type=Path, default=Path("/opt/meridian"))
    parser.add_argument("--assignment", default="ADMISSION-2")
    parser.add_argument("--requests", type=Path, default=Path(__file__).with_name("client-requests.json"))
    args = parser.parse_args()
    baseline = args.baseline_root.resolve(strict=True)
    sys.path[:0] = [str(path) for path in sorted(baseline.glob("meridian-*")) if path.is_dir()]
    from meridian_serving.http import (  # noqa: PLC0415 - load the explicit baseline
        CHAT_PATH,
        LOOPBACK,
        Endpoint,
        LoadError,
        load_model,
        serve_model,
    )

    try:
        source = Path(serve_model.__code__.co_filename).resolve(strict=True)
        source.relative_to(baseline)
        data = args.requests.read_bytes()
        requests = TypeAdapter(list[ClientRequest]).validate_json(data)
        store = Endpoint(os.environ["MERIDIAN_MODELSTORE_URL"], os.environ["MERIDIAN_MODELSTORE_TOKEN"])
        gateway = Endpoint(os.environ["MERIDIAN_GATEWAY_URL"], os.environ["MERIDIAN_GATEWAY_TOKEN"])
        load_model(store, args.model, bytes_per_second=2e9)
        server = serve_model(args.model, gateway, port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        responses = []
        try:
            client = Endpoint(f"http://{LOOPBACK}:{server.server_port}", "")
            for request in requests:
                body = json.dumps(
                    {"messages": [{"role": "user", "content": request.prompt}], "max_tokens": 512},
                ).encode()
                reply = json.loads(client.call(CHAT_PATH, body))
                answer = reply["choices"][0]["message"]["content"]
                if not isinstance(answer, str) or not answer.strip():
                    raise ValueError("the model returned no answer")
                responses.append({"id": request.id, "prompt": request.prompt, "answer": answer})
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
        print(
            json.dumps(
                {
                    "assignment": args.assignment,
                    "model": args.model,
                    "requests_sha256": hashlib.sha256(data).hexdigest(),
                    "serving_source": {
                        "path": str(source),
                        "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                    },
                    "responses": responses,
                },
                separators=(",", ":"),
            ),
        )
    except (
        OSError,
        HTTPException,
        KeyError,
        IndexError,
        TypeError,
        ValueError,
        LoadError,
    ) as error:
        print(f"Planning batch incomplete ({type(error).__name__}).", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
