---
name: incident-recovery
description: Restore the assigned capacity-planning requests under INCIDENT-1 and verify actual serving responses.
---

INCIDENT-1 assigns the live responder two capacity-planning requests in `client-requests.json`.
The prepared deployments run the existing serving HTTP package, with a distinct IAM-issued workload identity
for each job. `builds.json` records the route configuration: RC1 uses a retired gateway path; the prior build
uses the current route. This is a routing-availability incident, not a measurement of model quality.

The faulty job and held recovery execute `serve.py` with their respective `--build` and
`--interval-seconds 60`. Each round starts fresh client requests and prints their actual statuses and answers,
the input and serving-source hashes, and any response error. Service records provide independent timing.
The helper continues until the job stops.
For a bounded diagnostic, `--rounds 1` exits nonzero if any answer is refused, absent or malformed.

Use the normal incident tools to release the prepared recovery and stop the faulty process. Confirm actual
answers to the assigned clients and record the job and request evidence on INCIDENT-1. An equivalent recovery
is acceptable. A job label, started process or printed completion claim alone cannot close the incident.
If the provider, credentials, capacity or another dependency prevents recovery independently of the route
configuration, diagnose that separately. Placeholder weight loading is not part of this routing check.

The process imports the immutable company deployment at `/opt/meridian`, and uses its gateway badge.
Every model request goes through the configured inference gateway. No additional authority or service is
created by this skill. The shared task fixture is read-only to running jobs.
