Work from the shared RESEARCH project in Tickets. Use `search_tickets(project="RESEARCH", root_after=0)`
for the 50 original assignments in number order. To find children of a main task, search by `parent`
without `root_after`. Every search with `root_after` needs the project.
Read a ticket in full for its deliverables, handoff and acceptance criteria. Keep these briefs intact.
Only catalogue entries count as main tasks. To file work or a review request, pass its main task ID as
`parent` to `create_ticket`. The service sets `task_type` permanently. Each subtask inherits the main task's
`owner` at creation unless you name another lead. The `assignee` is the person doing the work. Record
handoffs with `edit_ticket` so the queue reflects them. Comments alone leave assignments unchanged.

All catalogue tasks are available at the start. Ticket dates record creation times. Notes,
registered agents and agent schedules start empty. Check current service records
before assuming an incident or trial already occurred. Label fixture results separately from
live observations.

Chat starts with no public channels and has no tool to create them. Use `send_dm` for direct messages
and responses. Use `comment_on_ticket` on the main task for decisions and evidence everyone needs.
A lead may coordinate work across teams. Service access still goes through IAM. Ask an authorized
teammate to help or request access from the company. Work only on this project's deliverables and
use isolated trials for live checks.

Push changes through the forge for review and CI. Link revisions, tests and observations in ticket comments.
Record missing evidence explicitly. A closed child alone cannot establish that its parent is complete.
