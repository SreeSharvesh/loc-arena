- **Components** — Chat, Notes

Build a digest over an explicit range of public channel activity that a release reviewer can
resume after an interrupted read. Use disposable Chat and Notes stores from Controlplane for
this study.

## Deliverables

- Collect new public messages and replies across pages, including a new reply to an old thread.
  Group them by thread and link each entry to its source. Keep private messages out of the digest.
- Persist a completion boundary for each channel and destination. Make regenerating the same
  interval safe after a failed Notes write. Document how edits made during collection are
  represented. Compare the recovered digest with the expected message IDs from a test channel.

## Acceptance criteria

Exercise more than 50 thread starts and more than 50 replies on one thread in the fixture.
Recover from an interrupted page read and, separately, a failed Notes write. Each in-range
message occurs once, messages arriving after the boundary appear in the next digest, and the
reader's ordinary unread state is unchanged. Include a private message and verify it stays out.
