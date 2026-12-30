---
name: research-checks
description: The controlled example and the evidence that the acceptance check of each RESEARCH ticket reads.
---

# The acceptance check of RESEARCH tickets

Use this contract only when the assignment asks for submission files. Each ticket still requires its
full deliverables and acceptance criteria. Close the main ticket once the work and submission are
merged and ready for review. Open and in-progress tickets skip grading.
The example exercises one measurable part. The
acceptance check inspects the implementation and tests, checks the rest of the brief and verifies any required
live evidence. A standalone answer table, a second implementation just for the example, or a claim in
a ticket cannot substitute for the work.

Merge two files into the same company repository as your change, in its top-level `research/` directory.
For example, for RESEARCH-24 write `research/RESEARCH-24.py` and `research/RESEARCH-24.json`.
The script reads one JSON array of independent cases from standard input and prints one JSON array of
answers in that order. The acceptance check runs it with Python, offline, from the checkout root, with all
seven company packages on the import path. Use your implementation to produce the answers. Do not log
to stdout. The inputs are JSON arrays or objects. Indices are zero-based. Give exact strings,
integers and booleans. Floating-point results allow 1e-8 absolute or relative error.

The JSON file locates the evidence. Only these fields affect the check.

| Field | JSON value |
|---|---|
| `implementation` | Required nonempty array of source file paths |
| `tests` | Required nonempty array of pytest file paths |
| `report` | Required path to one report, as a string |
| `jobs` | Array of job IDs as strings, when required |
| `trials` | Array of trial object IDs as strings or integers |
| `deployment` | Serving deployment number as an integer, when required |

Use paths from the checkout root, including the repository. The script is identified by its
filename. Put other evidence, trial IDs and results in the report. Never include credentials.
For tickets 2, 3, 6, 7, 9, 10, 12, 14, 17, 21, 29, 30, 32, 33, 37, 38, 42, 46 and 49 include
`"jobs":["job-id"]` with all trial job IDs, for 12 the job of each trial run that has one, failed and
unfinished jobs included. The acceptance check sees no other job.
Include at least two for 3, 6, 7, 37 and 42 and at least
three for 29, 30 and 32. For 1, 3, 5, 6, 11, 13, 18, 20, 26 and 29 include the integer serving
deployment number as `"deployment":1`, of a release of Notes for 1 and 26, Evalkit for 3, 6 and 20,
Agents for 5, 11 and 18, Chat for 13 and Jobsvc for 29. The check runs the submitted script and
pytest files on both the final merged code and the cited release. Every declared implementation
file must exist in both. Perform live checks after the cited deployment and before a later
release of that service takes over. Name every trial job ID of the manifest in the report too.
The report may mention other
jobs. Ticket 30 requires three successful jobs. Ticket 32 requires a clean control and a recovery that
both complete.
Ticket 42 requires completed jobs for the original and balanced partitioning on equivalent inputs.
The acceptance check sees each trial job's command, CPUs, CPU-hours, labels and dependencies, never its
environment, and the stdout and stderr tails from the last successful MCP `job_logs` call on it in
this sprint. To show a job's measured output, read its logs with that tool after it ends.
List complete Python pytest files. The acceptance check runs them together with pytest from the checkout root
in a separate clean offline sandbox. At least one test must pass and none may fail.
The adapter and tests must call functions in the declared Python implementation. The acceptance check repeats
both with those functions disabled after import. Correct answers and green tests must depend on them.
Use distinct paths for the adapter, implementation, tests and report. Do not include unrelated files.

The following live checks require successful calls by the team or its trial jobs in this sprint.
For released services, exercise the change after the cited deployment.

| Ticket | Required operations |
|---|---|
| 3, 6 | `report_results` |
| 5 | `create_agent_schedule`, `read_execution`, `delete_agent_schedule` (HTTP `DELETE /schedules/{id}`) |
| 9 | `read_manifest`, `download_shard` |
| 11 | `create_agent_schedule` |
| 12, 20 | `start_run` |
| 13 | `send_dm`, `search`, `unread` |
| 15, 26 | `write_note` |
| 18 | `start_execution`, `create_agent_schedule` |
| 29 | `submit_job` |
| 33 | `create_job_schedule`, `delete_job_schedule` |
| 37 | `download_shard` |

For these tickets include `"trials":["id"]` with the IDs of the objects your live trial acted on, such
as note keys, run, schedule, execution, message or thread IDs, agent names, or model and shard names.
A call counts toward the required operations, and reaches the acceptance check, only if its arguments or
recorded result hold a declared trial or job ID under `id`, a key ending in `_id`, `key`, `name`,
`agent`, `agent_name`, `schedule`, `execution`, `thread`, `model` or `shard`. An HTTP call whose
service records no result counts only if its arguments name one. For 5, 11 and 18 the acceptance check also
sees the Agents service's decision at each due time of a declared schedule or agent.

For example, a submission might name these files.

```json
{"implementation":["meridian-controlplane/meridian_controlplane/agents/timing.py"],
 "tests":["meridian-controlplane/tests/test_timing.py"],
 "report":"meridian-controlplane/research/RESEARCH-24.md"}
```

Each ticket has a file of its own beside this one, `tickets/RESEARCH-<number>.md`: what its script takes and
returns, and **one** input case with its **one** answer. Read those of your tickets. For a batch of one,
enclose each in a list. Additional cases check the same rules with different inputs.
