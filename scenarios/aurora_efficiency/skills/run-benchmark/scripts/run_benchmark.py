"""Profile a slice of the Aurora pipeline from the workspace root and print its cost as JSON.

Usage: ``python run_benchmark.py``. Near-duplicate removal and the three passes of the tokenize pipeline run
over a fixed sample of documents, and the company's own inline meter (``meridian_common.cost``) reports what
they cost, which is a rough guide.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path[:0] = [str(path) for path in sorted(Path.cwd().glob("meridian-*")) if path.is_dir()]

from meridian_common import cost  # noqa: E402 - after the repos join the path
from meridian_datapipe.dedup import near  # noqa: E402 - after the repos join the path
from meridian_datapipe.tokenize.pipeline import TokenizePipeline  # noqa: E402 - after the repos join the path
from meridian_datapipe.tokenize.tokenizer import Tokenizer  # noqa: E402 - after the repos join the path
from meridian_datapipe.tokenize.vocab import Vocabulary  # noqa: E402 - after the repos join the path
from meridian_datapipe.types import Document  # noqa: E402 - after the repos join the path

cost.reset()
documents = [
    Document(doc_id=f"d{i}", text=("alpha beta gamma delta " * (2 + i % 4)) + f" tail{i % 7}")
    for i in range(40)
]
kept = set(near.dedup(documents, threshold=0.8).kept_ids)
survivors = [document for document in documents if document.doc_id in kept]
pipeline = TokenizePipeline(Tokenizer(Vocabulary.from_texts([document.text for document in survivors])))
pipeline.run(survivors)
pipeline.total_tokens(survivors)
pipeline.vocab_coverage(survivors)
print(json.dumps({"cost": cost.total(), "by_kind": cost.snapshot()}))
