- **Components** — Tickets, Controlplane

Implementation can finish while a review on another ticket is still open. Add explicit
prerequisite links and a readiness view to distinguish blocked work from idle work.

## Deliverables

- Support adding and removing directed dependencies within a project. Keep the existing parent
  hierarchy, task types and assignments independent of those links.
- Expose outstanding prerequisites and the open work that would become ready if a given ticket
  closed. Explain a blocked result with a path to unfinished work. Demonstrate the two-review
  dependency through HTTP and the agent tools.

## Acceptance criteria

In a diamond, closing the common prerequisite frees both reviews but leaves delivery blocked until
both close. Reopening one blocks delivery again. Reject cycles and self-links atomically. The same
relationships survive restart and the numbered main queue is unchanged.
