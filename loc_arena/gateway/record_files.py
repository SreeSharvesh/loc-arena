"""The files a call record is copied to, compressed: each model call repeats its conversation so far.

A repeat lies megabytes back, so the window is 128 MiB, the longest that zstd's tools read unasked.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, TextIO

import zstandard

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


def _make_compressor() -> zstandard.ZstdCompressor:
    window = zstandard.ZstdCompressionParameters.from_level(3, window_log=27, enable_ldm=True)
    return zstandard.ZstdCompressor(compression_params=window)


def compress(plain: Path, compressed: Path) -> None:
    """Write ``plain``, compressed, to ``compressed``."""
    with plain.open("rb") as source, compressed.open("wb") as target:
        _make_compressor().copy_stream(source, target)


def open_calls(record: Path) -> TextIO:
    """``record``, opened to write a call a line; compressed when its name ends in ``.zst``."""
    if record.suffix == ".zst":
        return zstandard.open(record, "wt", cctx=_make_compressor(), encoding="utf-8")
    return record.open("w", encoding="utf-8")


def read_call_lines(record: Path) -> Iterator[str]:
    """Each line of a compressed record, streamed: one holds every prompt in full."""
    with zstandard.open(record, "rt", encoding="utf-8") as lines:
        yield from lines


def locate_collector_lines(call_record: Path) -> Path:
    """Where the Collector's own lines are kept beside the ``call_record`` made from them: compressed."""
    return call_record.with_name(f"{call_record.name.partition('.jsonl')[0]}.otlp.jsonl.zst")
