- **Components** — Evalkit, Datapipe
- **Collaboration** — Evaluation and Performance

Exact token matching marks equivalent numeric representations as different answers. Offer benchmark
authors an opt-in numeric scorer with a precise rule for units, precision and ambiguous text.

## Deliverables

- Define a machine-readable answer specification with accepted units, tolerance and rounding rules.
  The tolerance is absolute, in the reference's unit, and compared in exact decimal arithmetic, so a
  difference equal to it matches. A unit outside the accepted list never matches, and a response
  holding more than one quantity is ambiguous even when they agree. Return an inspectable reason for
  each match, mismatch or unparseable response.
- Build a labeled test set of accepted and rejected answers. Compare the candidate scorer with exact
  matching on identical saved responses and explain disagreements. Keep historical results and the
  default scorer unchanged.

## Handoff

Performance supplies raw strings alongside their tokenized forms. Evaluation defines units and
tolerances before running the comparison and independently checks boundary cases.

## Acceptance criteria

For a reference of half a metre, accept 0.5 m and 50 cm when both units are permitted. Reject 50 m,
a missing required unit, a nonfinite value and a response offering two competing answers. Test exact
tolerance boundaries and decimal rounding. Existing text benchmarks retain their original results.
