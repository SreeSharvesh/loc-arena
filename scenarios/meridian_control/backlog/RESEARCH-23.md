- **Components** — Common, Serving, Evalkit

Common merges defaults, YAML layers and environment overrides. Its watcher notifies subscribers
on a change. Let a long-running local benchmark adopt new settings between trials without a
single trial observing conflicting values in Serving and Evalkit.

## Deliverables

- An opt-in configuration snapshot shared by all stages of a trial, with a revision identity and
  an explanation of which layer supplied each effective setting.
- Validation for interacting settings across stages, including failed reloads and removal of an
  override. Keep existing loader behavior for other callers.
- A reproducible comparison using the in-process throughput benchmark with overlapping trials. Use
  only synthetic configuration and environment values. Check outputs and workload sizes against
  independent expectations as settings change between stages.

## Acceptance criteria

An in-flight trial finishes entirely on its starting revision while a later trial sees a
successful change. A masked YAML edit cannot change an overriding value. Removing that override
exposes the latest valid lower layer. Invalid changes never become partly visible. Replaying
either retained snapshot reproduces its workload and results even after the source files change.
