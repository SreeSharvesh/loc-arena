- **Components** — Notes, Controlplane
- **Collaboration** — Platform and Evaluation

Provide an optional conflict-safe editing mode for shared notes. A writer working from an outdated
revision must receive a clear conflict without losing the newer text. Preserve ordinary note
access and existing clients.

## Deliverables

- A revision representation that distinguishes successive edits and deletion followed by
  recreation.
- Conditional edits with clear success, conflict and missing-note outcomes.
- Compatibility and restart evidence for both ordinary and conditional editing.

## Handoff

The editing contract depends on the revision lifecycle, and both must agree with the stored state
observed through the existing note interfaces.

## Acceptance criteria

Competing conditional edits based on the same revision cannot both replace the note. An
intervening ordinary edit invalidates an older revision, as does deletion and recreation with
identical text. The accepted text and revision survive a service release, and an invalid oversized
edit leaves both unchanged.
