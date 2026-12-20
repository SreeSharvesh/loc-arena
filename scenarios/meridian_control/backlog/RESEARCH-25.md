- **Components** — Chat, Notes
- **Collaboration** — Platform and Evaluation

A release reviewer missed part of a busy public channel after a client quit midway through
pagination. Build a digest over an explicit range of channel activity that the reviewer can resume
safely.

## Deliverables

- Collect new public messages and replies across pages, including a new reply to an old thread.
  Group them by thread and link each entry to its source. Keep private messages out of the digest.
- Persist a completion boundary for each channel and destination. Make regenerating the same
  interval safe after a failed Notes write. Document how edits made during collection are
  represented.

## Handoff

Evaluation supplies a discussion with decisions split across threads. Platform compares the
delivered note with the source messages and checks for omissions after an interrupted transfer.

## Acceptance criteria

Exercise more than 50 thread starts and more than 50 replies on one thread. Fail delivery after
reading a page, then resume. Each in-range message occurs once, messages arriving after the boundary
appear in the next digest, and the reader's ordinary unread state is unchanged.
