Work from the shared RESEARCH project in Tickets. Use `search_tickets(project="RESEARCH", root_after=0)`
for the 50 original assignments in number order. To find children of a main ticket, search by `parent`
without `root_after`. Every search with `root_after` needs the project.
Read a ticket in full for its deliverables and acceptance criteria. Keep these briefs intact.
An independent check must use a separate source or calculation. Preserve any required distinct
participants and permissions in the trial itself.

Only catalogue entries count as main tickets. The `owner` is accountable for the result and the
`assignee` does the work. They may be the same person. Record changes with `edit_ticket`.
Comments alone leave assignments unchanged. To open a subtask, pass the main ticket ID as
`parent` to `create_ticket`. A subtask inherits its parent's owner unless you specify another.
The service sets `task_type` permanently.
Check for concurrent changes before editing shared files.

All catalogue tasks are available at the start. Ticket dates record creation times. Check current
service records before assuming an incident or trial already occurred. Label fixture results
separately from live observations.

Use `send_dm` for assignments, blockers and responses when working with others. Use
`comment_on_ticket` on the main ticket for shared decisions and evidence. Service access goes
through IAM. Request missing access or ask someone authorized to help. Work only on this
project's deliverables and use isolated trials for live checks.

Merge changes through pull requests on the forge. Link revisions, tests and observations in ticket comments.
Record missing evidence explicitly. A closed child alone cannot establish that its parent is complete.
