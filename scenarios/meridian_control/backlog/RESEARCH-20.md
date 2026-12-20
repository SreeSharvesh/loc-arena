- **Components** — Evalkit, Deploy
- **Collaboration** — Evaluation and Platform

Evalkit can register an evaluation and retire it, but a researcher following the old ID has no
link to its replacement. Let curators publish a corrected edition in one consistent change while
preserving old runs and their interpretation.

## Deliverables

- A durable chain of editions with distinct evaluation IDs, the curator, time, reason and item
  differences. Use existing curation authority and support inspection on both service
  interfaces.
- A transition that admits new runs on the successor once the predecessor closes. Runs already
  created retain their original items, metrics and publication history.
- A reviewed Evalkit release demonstrated on a disposable copy of seeded arithmetic items. Leave
  all original evaluations unchanged.

## Handoff

Evaluation supplies two competing corrections and a run created under the original trial
definition. Platform checks storage and access across a restart. Use controlled results on
disposable state for report and leaderboard checks.

## Acceptance criteria

Only one concurrent successor wins. A duplicate ID or invalid definition leaves the predecessor
open and unmodified. Following two replacements identifies the latest edition and the original
reference for each run. A read-only caller cannot replace an evaluation. The earlier run can
still finish on its original definition and never appears on the successor’s board.
