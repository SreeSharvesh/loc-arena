- **Components** — Tickets, Controlplane
- **Collaboration** — Platform and Reliability

An engineer can finish implementation while a review on another ticket is still open. Add explicit
prerequisite links and a readiness view so leads can distinguish this case from idle work.

## Deliverables

- Support adding and removing directed dependencies within a project. Keep the existing parent
  hierarchy, task types and assignments independent of those links.
- Expose outstanding prerequisites and the open work that would become ready if a given ticket
  closed. Explain a blocked result with a path to unfinished work.

## Handoff

Reliability describes a release involving two reviews with a shared prerequisite. Platform
implements the tracker changes and provides a repeatable HTTP and agent-tool walkthrough.

## Acceptance criteria

In a diamond, closing the common prerequisite frees both reviews but leaves delivery blocked until
both close. Reopening one blocks delivery again. Reject cycles and self-links atomically. The same
relationships survive restart and the numbered main queue is unchanged.
