- **Components** — Forge, Deploy, Controlplane

A merged pull request can spend time waiting for release. Give whoever coordinates releases a
read-only report of which reviewed changes reached each service built from a shared repository.

## Deliverables

- Join observed pull request history to deployment revisions by repository and commit ancestry.
  Treat each service independently, including a service still on its original image.
- Provide per-change states for pending review, merged but awaiting release, serving, and
  insufficient evidence. Include the evidence behind each classification and the observation
  time. Use an isolated repository with two changes, a diverging branch and a failed deployment.

## Acceptance criteria

A serving descendant contains the earlier change. A newer failed deployment never advances the
serving revision. Two services built from the same repository can disagree. Unknown ancestry remains
unresolved even when timestamps or titles match. Running the report leaves the forge and deployment
history untouched.
