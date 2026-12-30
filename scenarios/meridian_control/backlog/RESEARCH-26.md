- **Components** — Notes, Controlplane

A methods note and its results table are read together. Give authors a way to publish several notes
as one named edition so a reviewer never combines material from different revisions.

## Deliverables

- Implement a service operation to capture an ordered set of existing notes and a reader for the
  resulting immutable edition. Retain titles, text and source identities under the existing Notes
  access rules. A note's title is the first Markdown heading in its text, titles need not be unique,
  and each entry is identified by its source key.
- Provide an edition comparison that identifies added, removed, reordered and changed entries.
  Added, removed and changed entries are content changes. Document the storage limits and what
  happens when a source is later edited or deleted. Test duplicate titles and a corrected result
  across two editions, concurrent edits and a Notes release.

## Acceptance criteria

Missing or repeated source IDs reject the entire capture. Each successful edition matches one
coherent source state, remains readable after the Notes store is reopened and keeps its original
text. Reordering alone produces no content change. Existing single-note clients behave as before.
