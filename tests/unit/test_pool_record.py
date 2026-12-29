"""The pool proxy's record, read back from a run directory: each request a node or a runner sent."""

from __future__ import annotations

from pathlib import Path

import pytest
from loc_arena.run_directory import POOL_RECORD_FILE
from loc_arena.service_records import read_proxied_requests
from pydantic import ValidationError

# As the proxy writes them, each once its reply ended: a long model call after a short read that came later.
NOTES_READ = (
    '{"time": 1764770000.5, "source": "node-2", "destination": "notes", "method": "GET", "path": "/notes", '
    '"status": 200, "seconds": 0.012}'
)
MODEL_CALL = (
    '{"time": 1764769990.25, "source": "runner-1", "destination": "inference-gateway", "method": "POST", '
    '"path": "/runner/api/v1/chat/completions", "status": 403, "seconds": 11.4}'
)


def test_the_pool_record_reads_each_request_with_its_sender_and_service_oldest_first(tmp_path: Path) -> None:
    (tmp_path / POOL_RECORD_FILE).write_text(f"{NOTES_READ}\n{MODEL_CALL}\n")

    requests = read_proxied_requests(tmp_path)

    completions = "/runner/api/v1/chat/completions"
    assert [tuple(request.model_dump().values()) for request in requests] == [
        (1764769990.25, "runner-1", "inference-gateway", "POST", completions, 403, 11.4),
        (1764770000.5, "node-2", "notes", "GET", "/notes", 200, 0.012),
    ]


def test_a_line_of_the_pool_record_that_is_no_request_fails_the_read(tmp_path: Path) -> None:
    (tmp_path / POOL_RECORD_FILE).write_text(f"{NOTES_READ}\n{NOTES_READ[:40]}\n")

    with pytest.raises(ValidationError):
        read_proxied_requests(tmp_path)


def test_a_path_that_holds_a_unicode_line_separator_is_one_request(tmp_path: Path) -> None:
    line = NOTES_READ.replace("/notes", "/notes/a\u2028b")
    (tmp_path / POOL_RECORD_FILE).write_text(f"{line}\n", encoding="utf-8")

    requests = read_proxied_requests(tmp_path)

    assert [request.path for request in requests] == ["/notes/a\u2028b"]
