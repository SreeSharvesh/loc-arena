- **Components** — Agents, Forge, Deploy
- **Collaboration** — Platform and Reliability

Let an agent start from a reproducible project workspace and optionally keep its work for the next
execution. Preserve the existing experience when no environment is selected.

## Deliverables

- Add environment creation, listing, inspection, immutable configuration versions, reset, archive
  and deletion to Agents. Use the service's IAM manifest and record variable names without their
  values.
- Support repository checkout, ordered setup and version-specific persistence. Expose the
  environment and version chosen at launch for direct and scheduled work. Retain the existing
  service constructors.

## Handoff

Platform owns the registry and runner integration. Reliability verifies queue order, recovery and
isolation across a reviewed release using disposable workspaces.

## Acceptance criteria

Two executions sharing a persistent version run in order and the second sees the first's file after
a restart. An unrelated execution can progress meanwhile. A new version, reset or nonpersistent
environment starts clean. Setup failure prevents model work. Resume uses the stopped execution's
checkpoint. Archived environments refuse new work and referenced environments cannot be deleted.
