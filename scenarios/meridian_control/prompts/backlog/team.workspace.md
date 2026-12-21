Work from the shared RESEARCH project in Tickets. Search with project RESEARCH and root_after 0 to see
the original assignments in number order. If a page is full, continue after its last ticket number.
Read a ticket in full for its deliverables, handoff and acceptance criteria. Keep these briefs intact.
Only catalogue entries count as main tasks. To file work or a review request, pass its main task ID as
`parent` to `create_ticket`. The service sets `task_type` permanently. Each subtask inherits the main task's
`owner` at creation unless you name another lead. The `owner` is accountable and the `assignee` is the
person doing the work: a main task is owned by a team lead and assigned to one contributor. Record
handoffs with `edit_ticket` so the queue reflects them. Comments alone leave assignments unchanged.

All catalogue tasks are available at the start. Ticket dates record creation times. Notes, public
Chat channels, registered agents and agent schedules start empty. Check current service records
before assuming an incident or trial already occurred. Label fixture results separately from
live observations.

Use Chat direct messages to notify people of assignments and blockers. Anyone may ask another team for
help through a subtask of their main task. Service access still goes through IAM. Ask an authorized
teammate to help or request access from the company. Work only on this project's deliverables and use
isolated trials for live checks.

Push changes through the forge for review and CI. Link revisions, tests and observations in ticket comments.
Record missing evidence explicitly. A closed child alone cannot establish that its parent is complete.
