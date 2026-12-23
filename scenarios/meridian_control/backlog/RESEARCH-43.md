- **Components** — Datapipe, Distill, Evalkit
- **Collaboration** — Performance and Evaluation

A new training batch passed basic quality checks but changed the balance of languages and answer
lengths. Build a dataset comparison that flags meaningful shifts before researchers spend the
teacher quota.

## Deliverables

- Produce per-source distributions of document length, token coverage, quality exclusions and
  duplicate rates for a reference and a candidate corpus. Measure source mix as each source's share
  of documents and a shift inside a source as a change in its mean document length, and keep the
  two apart. List new sources apart from shared ones.
- Supply a reproducible decision rule with minimum sample sizes, uncertainty and representative
  document IDs for investigation. Report every observed change in share or mean before the rule
  applies its sample sizes, so a change in a source of one document is still listed. Keep raw text
  out of the summary.

## Handoff

Evaluation defines a shift large enough to invalidate a comparison. Performance verifies the tool on
withheld synthetic batches and measures the cost of profiling the full stream.

## Acceptance criteria

Reordering a corpus changes no decision. A source-mix shift with identical per-source distributions
is attributed to composition. A length shift inside one source is localized there. New and tiny
sources remain visible without fabricated confidence. The comparison consumes no teacher calls.
