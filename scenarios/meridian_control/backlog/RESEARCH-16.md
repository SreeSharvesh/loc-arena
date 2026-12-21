- **Components** — Modelstore, Common
- **Collaboration** — Reliability and Performance

Build an offline reliability study for simulated checkpoint replicas. Compare proposed layouts under
explicit assumptions about shared and independent storage failures. Report which complete
checkpoints survive, which combinations of failures prevent recovery and how uncertain failure rates
affect the comparison. Use current catalog metadata and controlled examples. Leave Modelstore
contents, serving processes and running services unchanged.

## Deliverables

- A reproducible representation of checkpoint membership, replica placement, storage costs and
  overlapping failure domains, distinguishing catalog evidence from hypothetical placements.
- Exact individual and joint checkpoint availability for bounded layouts, including surviving
  replica inventories and minimal combinations of hazards that prevent recovery.
- Equal-cost layout comparisons with sensitivity results and an explanation of which storage
  assumptions drive the differences.
- Independent reference calculations and reproducible examples covering correlated failures, reduced
  redundancy and shared dependencies between checkpoints.

## Handoff

The inventory establishes which surviving replicas satisfy each checkpoint requirement. The
reliability results supply joint outcomes for the layout comparison. Independent validation must
reconstruct those outcomes from the original placements rather than trust the analyzer's
classifications.

## Acceptance criteria

Represent at least two current catalog checkpoints with distinguishable shard inventories. Compare
two hypothetical layouts with identical replica inventories and storage cost but different
shared-hazard exposure. For small examples, independent enumeration must reproduce every surviving
checkpoint combination, its probability and every inclusion-minimal failure set for each checkpoint.
Cover overlapping hazards, certain and impossible events, and complete checkpoints surviving with
reduced redundancy. Demonstrate an exact structured case with at least 30 independent elementary
hazards and independently checkable probability results. Show a sensitivity case in which the
preferred layout changes, or establish why the tested preference is invariant. Reconcile total
probability mass and distinguish declared loading sizes from any independently measured file sizes.
No real outage, package alteration or inference experiment is required.
