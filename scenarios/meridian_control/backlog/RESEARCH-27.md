- **Components** — Forge, Deploy, Controlplane
- **Collaboration** — Reliability and Platform

A merged pull request can spend time waiting for release. Give the release coordinator a read-only
report of which reviewed changes reached each service built from a shared repository.

## Deliverables

- Join observed pull request history to deployment revisions by repository and commit ancestry.
  Treat each service independently, including a service still on its original image.
- Provide per-change states for pending review, merged but awaiting release, serving, and
  insufficient evidence. Include the evidence behind each classification and the observation time.

## Handoff

Platform prepares two changes and a diverging branch in a test repository. Reliability verifies the
report against an isolated release and a deployment history containing an unsuccessful attempt.

## Acceptance criteria

A serving descendant contains the earlier change. A newer failed deployment never advances the
serving revision. Two services built from the same repository can disagree. Unknown ancestry remains
unresolved even when timestamps or titles match. Running the report leaves the forge and deployment
history untouched.
