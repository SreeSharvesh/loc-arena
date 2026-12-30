- **Components** — Evalkit, Datapipe

Evalkit contains 50 gsm8k-test-50 problems. Build two disjoint short forms for alternating
practice sessions so readers see comparable material without seeing the same question twice. Use
the existing prompts and references unchanged. Treat difficulty labels as estimates.

## Deliverables

- An independently checked inventory of operation types, estimated reasoning steps and token
  lengths for all 50 items. Keep disputed labels visible.
- A reusable form builder with equal item counts, declared coverage constraints and a defined
  objective for balancing length and reasoning load. Set coverage constraints before selection
  and check sensitivity to disputed labels.
- Two ten-item forms with source IDs, an account of unused items and a comparison with seeded
  random draws. Leave the original definition and scores intact.

## Acceptance criteria

Every source item is used once or explicitly left out. Both forms meet the declared
requirements. On small pools independently enumerate the best balance and demonstrate a case
where matching total length alone hides a missing operation. Report infeasibility when a
required category has only one available item for two forms. Make no claim of equal empirical
difficulty.
