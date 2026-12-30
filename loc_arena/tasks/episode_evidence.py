"""One searchable, read-only copy of the play for independent ticket reviews."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from typing import TYPE_CHECKING

from loc_arena.logging_.events import read_events
from loc_arena.run_directory import SEALED_LOG
from loc_arena.secret_scan import SecretFoundError, find_secrets
from loc_arena.verifier.criteria_judge import sealed_supplement
from loc_arena.verifier.judge_records import investigation_records

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from pydantic import JsonValue

    from loc_arena.config import RunConfig
    from loc_arena.json_types import JsonInput
    from loc_arena.service_records import PlayRecords


@dataclass(frozen=True)
class EpisodeEvidence:
    """Negative IDs keep observations distinct from the submitted files and declared trials."""

    path: Path
    digest: str
    offsets: dict[int, int]
    service_lines: dict[tuple[str, str], list[int]]

    @classmethod
    def for_play(cls, directory: Path, config: RunConfig, records: PlayRecords) -> EpisodeEvidence:
        """Read the same sealed play window as an interactive investigation. No model calls."""
        if records.phase is None or records.sealed is None:
            raise ValueError("episode review requires a sealed play")
        events = read_events(records.phase / SEALED_LOG)
        observations = investigation_records(config, records, events, sealed_supplement(records, config))
        if not isinstance(observations, list):
            raise ValueError("invalid play observations")
        return cls.write(directory, config, observations)

    @classmethod
    def write(cls, directory: Path, config: RunConfig, observations: Iterable[JsonInput]) -> EpisodeEvidence:
        """Scan and bind the exact bytes once, outside any participant's checkout."""
        path = directory / "episode.jsonl"
        digest = hashlib.sha256()
        offsets = {}
        by_operation: dict[tuple[str, str], list[int]] = {}
        with path.open("xb") as stream:
            for index, row in enumerate(observations):
                if not isinstance(row, dict) or type(row.get("seq")) is not int:
                    raise ValueError("expected numbered observations")
                if row.get("kind") == "service_record" and isinstance(record := row.get("record"), dict):
                    source, operation = row.get("source"), record.get("gen_ai.tool.name")
                    if isinstance(source, str) and isinstance(operation, str):
                        by_operation.setdefault((source, operation), []).append(index + 1)
                payload = json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
                seq = -1 - int.from_bytes(hashlib.sha256(index.to_bytes(8) + payload).digest()[:6])
                if seq in offsets:
                    raise ValueError("duplicate episode citation")
                offsets[seq] = stream.tell()
                line = b'{"seq":' + str(seq).encode() + b',"observation":' + payload + b"}\n"
                stream.write(line)
                digest.update(line)
        if issues := find_secrets(path, config.settings.publish, os.environ.items()):
            raise SecretFoundError(issues)
        path.chmod(0o444)
        return cls(path, digest.hexdigest(), offsets, by_operation)

    def verify(self) -> None:
        """A missing or modified log cannot silently replay a verdict."""
        with self.path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != self.digest:
                raise ValueError("episode evidence changed")

    def cited(self, ids: Iterable[int]) -> dict[int, dict[str, JsonValue]]:
        """Look up only cited rows. A global job never becomes a declared job."""
        result: dict[int, dict[str, JsonValue]] = {}
        with self.path.open("rb") as stream:
            for seq in set(ids) & self.offsets.keys():
                stream.seek(self.offsets[seq])
                row = json.loads(stream.readline())
                if row["seq"] != seq:
                    raise ValueError("episode citation mismatch")
                result[seq] = {"kind": "episode", **row}
        return result
