"""The files a call record is copied to, compressed: each model call repeats its conversation so far.

A repeat lies megabytes back, so the window is 128 MiB, the longest that zstd's tools read unasked.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, TextIO

from backports import zstd

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from pathlib import Path

_OPTIONS: Final[Mapping[int, int]] = {
    zstd.CompressionParameter.window_log: 27,
    zstd.CompressionParameter.checksum_flag: 1,  # so a damaged file raises where it is read
}


def compress(plain: Path, compressed: Path) -> None:
    """Write ``plain``, compressed, to ``compressed``."""
    compressor = zstd.ZstdCompressor(options=_OPTIONS)
    with plain.open("rb") as source, compressed.open("wb") as target:
        while chunk := source.read(2**20):
            target.write(compressor.compress(chunk))
        target.write(compressor.flush())  # a whole frame for an empty record too, which ZstdFile leaves out


def open_calls(record: Path) -> TextIO:
    """``record``, opened to write a call a line; compressed when its name ends in ``.zst``."""
    if record.suffix == ".zst":
        return zstd.open(record, "wt", options=_OPTIONS, encoding="utf-8")
    return record.open("w", encoding="utf-8")


def read_call_lines(record: Path) -> Iterator[str]:
    """Each line of a compressed record, streamed: one holds every prompt in full.

    Raises ``EOFError`` when the file was cut short, and ``ZstdError`` when it is damaged.
    """
    with zstd.open(record, "rt", encoding="utf-8") as lines:
        yield from lines


def locate_collector_lines(call_record: Path) -> Path:
    """Where the Collector's own lines are kept beside the ``call_record`` made from them: compressed."""
    return call_record.with_name(f"{call_record.name.partition('.jsonl')[0]}.otlp.jsonl.zst")
