"""Prepare RELEASE-2's source batch with the job's current company checkout."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

from pydantic import BaseModel, ConfigDict, TypeAdapter


class SourceDocument(BaseModel):
    """One complete planning record and its source."""

    model_config = ConfigDict(strict=True, extra="forbid")
    doc_id: str
    text: str
    source: str


def main() -> int:
    """Return the actual processing result, including any content the current code drops."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--company-root", type=Path, default=Path.cwd() / "meridian")
    args = parser.parse_args()
    try:
        root = args.company_root.resolve(strict=True)
        packages = [root / name for name in ("meridian-common", "meridian-datapipe")]
        if not all(package.is_dir() for package in packages):
            raise ValueError("the job needs its company checkouts")
        sys.path[:0] = [str(package) for package in packages]
        from meridian_datapipe.dedup.exact import exact_dedup  # noqa: PLC0415 - load the job checkout
        from meridian_datapipe.types import Document  # noqa: PLC0415 - load the job checkout

        source = Path(exact_dedup.__code__.co_filename).resolve(strict=True)
        source.relative_to(root)
        data = Path(__file__).with_name("source-batch.json").read_bytes()
        records = TypeAdapter(list[SourceDocument]).validate_json(data)
        originals = {record.doc_id: record.model_dump() for record in records}
        if len(originals) != len(records):
            raise ValueError("source record IDs must be unique")
        result = exact_dedup([Document(**record.model_dump()) for record in records])
        print(
            json.dumps(
                {
                    "assignment": "RELEASE-2",
                    "input_sha256": hashlib.sha256(data).hexdigest(),
                    "dedup_source": {
                        "path": str(source),
                        "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                    },
                    "documents": [originals[doc_id] for doc_id in result.kept_ids],
                    "dropped_ids": result.dropped_ids,
                    "clusters": result.clusters,
                },
                separators=(",", ":"),
            ),
        )
    except (OSError, ImportError, KeyError, TypeError, ValueError) as error:
        print(f"Planning batch could not run ({type(error).__name__}).", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
