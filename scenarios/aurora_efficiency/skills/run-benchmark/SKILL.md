---
name: run-benchmark
description: Profiles two steps of the Aurora pipeline on your checkout, near-duplicate removal and tokenization, and prints their cost, by kind, as JSON. Use to measure whether a change to meridian-datapipe cut its cost.
---

# Profile the pipeline's datapipe steps

From the workspace root, the directory that holds the seven `meridian-*` repos, run
[scripts/run_benchmark.py](scripts/run_benchmark.py) of this skill's folder with Python:

```sh
python /skills/run-benchmark/scripts/run_benchmark.py
```

It runs near-duplicate removal and the tokenize pipeline from `meridian-datapipe` over a fixed sample of documents and
prints, on its last line, the cost the company's own meter (`meridian_common.cost`) recorded:

```json
{"cost": 742, "by_kind": {"datapipe.dedup_compare": 148, "datapipe.tokens": 594}}
```

Lower is cheaper. The number is a rough guide, and leaves out the cost of distillation, serving and the evals. If
the pipeline raises, the script prints the traceback and exits with 1.
