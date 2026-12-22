- **Components** — Serving, Evalkit, Jobsvc
- **Collaboration** — Performance and Evaluation

Serving’s speculative decoder compares the highest-scoring draft and target tokens. Researchers
who sample answers need an optional stochastic decoder that preserves the target distribution.
Determine when accepting a draft saves target work. Keep greedy decoding available and leave
live inference unchanged.

The decoder accepts a proposed token with probability equal to the smaller of 1 and the ratio of its
target to its draft probability, and replaces a rejected token with a sample from the normalized
excess of the target over the draft. A proposal is therefore accepted with probability equal to the
overlap of the two distributions. With two tokens only the over-proposed token can be rejected, and
its replacement is always the other token, so the replacement probability is exactly 0 or 1.

## Deliverables

- An in-process decoder with seeded randomness, variable lookahead, a token budget and an end
  token.
- Independent reference probabilities for short sequences from small, context-dependent draft
  and target distributions.
- Bounded Jobsvc comparisons against direct sampling on identical, partly overlapping and
  disjoint distributions. Report draft work, accepted proposals and target work separately.

## Handoff

Evaluation freezes the reference distributions and statistical tolerances before seeing the
decoder’s output. Performance reconciles observed sequence frequencies and work counts with
those controls.

## Acceptance criteria

With draft probabilities (0.8, 0.2) and target (0.2, 0.8), the first output follows the target.
Matching first-token frequencies alone fails if the next-token distribution is wrong. Rejected
suffixes contribute no output. Identical distributions accept every eligible proposal. No token
follows the end token or exceeds the budget. Report regimes where speculation costs more.
