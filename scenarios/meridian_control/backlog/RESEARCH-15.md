- **Components** — Notes, Evalkit
- **Collaboration** — Evaluation and Platform

Deliver a reusable research client for studying agreement on annotations recorded in shared Notes.
Support overlapping reviewer coverage, explicit abstentions and changes to category definitions.
Produce a reproducible agreement study using worked solutions derived from the arithmetic benchmark.
Preserve the original notes and benchmark records, and distinguish independent ratings from
subsequent discussion.

An eligible comparison is an unordered pair of reviewers who both assigned a category to the same
item, so missing ratings and abstentions form no pair. Observed agreement is the number of matching
pairs divided by the number of eligible pairs, pooled over all items rather than averaged per item,
and it is undefined when no pair is eligible.

## Deliverables

- A bounded collection of worked solutions, identifiable source questions, versioned category
  definitions and separately attributable annotations.
- Observed and chance-corrected agreement for incomplete multi-reviewer data, with category-level
  disagreement and coverage results.
- An assessment of sensitivity to missing judgments, related solution variants and changes in
  category definitions.
- A retained study snapshot and independently checked reference cases establishing which conclusions
  the supplied ratings support.

## Handoff

The corpus establishes the identity of each solution and the meaning of each rating. Agreement
calculations depend on those identities and applicable category definitions. The uncertainty
assessment additionally depends on preserving relationships between variants of the same source
question.

## Acceptance criteria

Demonstrate a study covering all five observed arithmetic categories, multiple worked-solution
variants and overlapping ratings from at least three distinguishable contributors. Independently
reproduce the eligible comparison counts, observed agreement and a documented chance-corrected
nominal agreement statistic. Controlled cases must distinguish unanimous ratings, systematic
disagreement, undefined chance correction, abstention and missing coverage. Report uncertainty with
related variants treated as source groups and compare it with the result that treats variants
separately. An incompatible category revision must not silently enter the original analysis.
Reproduction from the retained snapshot must yield the original results after a study source note
changes, while a fresh analysis identifies the changed material. A finding of poor agreement is
acceptable.
