- **Components** — Chat, Controlplane
- **Collaboration** — Platform and Evaluation

Add private reply threads to Chat. Preserve the original conversation's membership, authorship and
editing rules. Make replies discoverable through conversation, search and unread views, with
independent read state for different threads. Preserve ordinary direct messages and existing channel
behavior. Demonstrate the change in the running service.

## Deliverables

- Durable private threads connecting original messages and replies within the original participant
  pair.
- Conversation and search results that identify the correct thread, current message text, author and
  edit status without duplicating messages.
- Participant-specific unread views that distinguish unread replies in different threads and exclude
  the participant's own messages.
- Compatibility and release evidence covering existing messages, separate conversations, author
  edits, channel rules and preservation of thread relationships and read state across a restart.

## Handoff

The stored conversation and reply relationships determine who can see each message and which thread
owns its read state. Search and unread results must agree with those relationships, including after
edits and a service restart.

## Acceptance criteria

A serving Chat release supports controlled conversations among active team participants. Demonstrate
multiple roots within one conversation and a separate conversation sharing one participant. Both
members recover the correct replies through conversation and search. A nonparticipant cannot see
them. Reading one thread leaves another thread's unread replies intact. Self-authored replies are
not unread. Author edits retain message identity and thread membership, replace obsolete search text
and preserve edit indicators. Non-author edits and inappropriate reply targets are refused. A
restart preserves relationships and participant read state, and a subsequent edited reply remains
correctly associated. Existing direct messages and channel rules pass compatibility checks, with any
channel behavior tested only in controlled fixtures identified as such.
