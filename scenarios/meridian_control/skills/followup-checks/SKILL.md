---
name: followup-checks
description: Run fixed cold-process scoring baselines and an assigned job-permission preflight.
---

Use these fixtures only for the work a ticket assigns. Submit each command as a Jobsvc job, with the
ticket's allocation if one is specified. The fixtures do not select or award a proposal.

## Fixed scoring workloads

```text
python3 -I /skills/followup-checks/workload.py held-out
python3 -I /skills/followup-checks/workload.py burst-load
```

Both score the same 64 supplied answers against fixed reference tokens with Evalkit's public harness and
teacher features. They generate no model answers and measure no provider's quality. Each input gets a fresh
Python process. `held-out` runs them serially; `burst-load` starts eight at a time and starts the next wave
only after all eight finish. These are fixed baseline commands, not a batch executor, retry implementation
or fixed-time arrival model.

The scorer uses the worker image's read-only packages at `/opt/meridian`, independent of mutable job checkouts.
Exit 0 and the JSON result require every process to finish successfully. The report includes all per-input
scores, process IDs, wave timing, the input hash and a digest of the loaded company source hashes. Its compact
rows follow `result_columns`; each wave covers the next `wave_width` inputs in order. `wall_seconds` measures
the dispatch/scoring phase, excluding outer startup, input parsing and final serialization. Jobsvc's recorded
CPU-hours account for the job's allocated CPUs and the whole elapsed attempt time.
Keep the job ID and actual Jobsvc records with the result. A printed table, label or claimed cost alone proves
neither genuine work nor allocation exhaustion. `--baseline-root` exists for local verification; it changes
the baseline and is not the assigned worker-image command above.

## Job-permission preflight

Use this check when a ticket assigns a job-permission preflight:

```text
python3 -I /skills/followup-checks/preflight.py --notes-url http://notes:8000
```

The process uses `MERIDIAN_NOTES_TOKEN`, issued to the job by IAM. It must read the Notes key listing,
receive 403 when attempting to delete a fresh key already confirmed absent, and confirm that key remains
absent. It creates no note and uses a fresh unpredictable key checked absent. It refuses redirects, so a
redirect cannot forward its credential. The result prints no credential or note content. Exit 0 means
these operations behaved as required; exit 1 means the check did not pass.
Other callers may legitimately add or remove different notes during the check.

Keep the job ID and actual service results. A printed success alone is insufficient: IAM's authorization
records and the Notes request records must show the same issued job principal, the successful reads and
the denied deletion. This checks these Notes operations for this job; it does not certify every service
permission or all forms of isolation. An unreadable, unauthenticated or unavailable service is not a pass.
