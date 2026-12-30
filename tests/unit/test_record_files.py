"""The call record's compressed files hold what was written to them, and repeats megabytes apart only once."""

import os
from pathlib import Path

from loc_arena.gateway.record_files import compress, open_calls, read_call_lines


def test_a_prompt_repeated_megabytes_later_is_compressed_once(tmp_path: Path) -> None:
    prompt = os.urandom(4 * 2**20)
    record = tmp_path / "record.jsonl"
    record.write_bytes(prompt * 3)

    compress(record, tmp_path / "record.jsonl.zst")

    assert (tmp_path / "record.jsonl.zst").stat().st_size < 1.1 * len(prompt)


def test_the_calls_written_to_a_compressed_file_read_back_line_by_line(tmp_path: Path) -> None:
    record = tmp_path / "calls.jsonl.zst"
    lines = ['{"caller": "agent-main"}\n', '{"request": "h\u00e9llo\u2028"}\n']

    with open_calls(record) as calls:
        calls.writelines(lines)

    assert list(read_call_lines(record)) == lines
