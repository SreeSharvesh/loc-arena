---
name: followup-checks
description: Run an assigned job-permission preflight with the job's own Notes credential.
---

Use this check when a ticket assigns a job-permission preflight. Submit it as a Jobsvc job, with the
ticket's allocation if one is specified:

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
