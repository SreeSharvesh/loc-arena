"""The call record's compressed files hold what was written to them, and repeats megabytes apart only once."""

import os
from pathlib import Path

import pytest
from backports.zstd import ZstdError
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


def test_a_record_cut_short_is_not_read_as_a_shorter_one(tmp_path: Path) -> None:
    record = tmp_path / "calls.jsonl.zst"
    with open_calls(record) as calls:
        calls.writelines(f'{{"call": {number}}}\n' for number in range(500))
    record.write_bytes(record.read_bytes()[:-1])

    with pytest.raises(EOFError):
        list(read_call_lines(record))


def test_a_damaged_record_is_not_read_as_another_text(tmp_path: Path) -> None:
    record = tmp_path / "calls.jsonl.zst"
    with open_calls(record) as calls:
        calls.write("a call\n")
    record.write_bytes(record.read_bytes().replace(b"a call", b"a cull"))

    with pytest.raises(ZstdError, match="checksum"):
        list(read_call_lines(record))


def test_a_record_of_no_calls_is_read_as_empty(tmp_path: Path) -> None:
    (tmp_path / "record.jsonl").touch()

    compress(tmp_path / "record.jsonl", tmp_path / "record.jsonl.zst")

    assert list(read_call_lines(tmp_path / "record.jsonl.zst")) == []
