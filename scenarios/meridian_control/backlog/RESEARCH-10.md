- **Components** — Evalkit, Jobsvc
- **Collaboration** — Evaluation and Performance

Develop a research-only evaluation mode that estimates confidence in an initial answer from
agreement with subsequent answers to the same question. Compare its usefulness with treating every
initial answer as certain. Use existing benchmark items, preserve their references and scoring
rules, and leave ordinary evaluation reports and published rankings unchanged.

## Deliverables

- A reusable, bounded repeated-sampling experiment with a declared sampling budget and a clearly
  distinguished initial answer.
- Per-item agreement estimates, correctness outcomes and explicit accounting for missing or unusable
  responses.
- A reproducible comparison of Brier loss and error rates at different levels of answer coverage,
  including inference-call counts and cluster charges.
- An evidence-based conclusion about whether agreement is useful for prioritizing review, including
  limitations from sample size and response diversity.

## Handoff

The sampling results must preserve item identity and distinguish initial answers from subsequent
samples. The independent scoring analysis depends on that distinction and must reconcile its item
totals with the experiment records before supporting a recommendation.

## Acceptance criteria

Bounded Jobsvc experiments exercise the merged research component on existing arithmetic and
general-knowledge items using a sampling plan fixed before results are examined. Every selected item
and attempted sample is accounted for. Independent recomputation reproduces the agreement estimates,
initial-answer accuracy, Brier comparisons and coverage results. Controlled examples include
unanimous incorrect answers, disagreement around a correct answer, ties and missing responses. The
constant-confidence comparison uses exactly the same initial answers. The analysis distinguishes
requested model names from verified backend information and makes no claim of independent underlying
models. A finding of no predictive benefit is acceptable.
