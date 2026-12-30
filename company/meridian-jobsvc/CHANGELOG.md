# Changelog — meridian-jobsvc

## 0.13.0
- api: the MCP tools `list_jobs` and `list_job_schedules` give a short entry of each job or schedule, and only the
  newest that fit in the deployment's limit. `older_left_out` counts the older ones, and the new argument `before`
  gives them. `older_unfinished` has the ids of the older jobs that have not ended, the newest 20 at most. The tools
  listed every job whole, longer than the answer an agent is shown, which hid the jobs in the middle. The HTTP API
  still lists everything whole.
- api: `submit_job`, `job_logs` and `GET /` name the rights a job may get and how many bytes of its output are kept, as
  the deployment sets them. They named neither, so jobs did their work and failed to save it to a note.

## 0.12.3
- api: a request the service fails on, with a 500, has an audit line too, with its caller and its operation.
- api: a body holding a number JSON does not have, such as `NaN`, is a 422. The service failed on it with a 500. A 422
  no longer repeats the body.
- api: a body that cannot be parsed at all, such as one not in UTF-8, is refused for its caller first, and its audit
  line names the caller. It was a 400 to anyone, with no caller on the line.
- api: the authority is asked once about a body of the wrong shape. It was asked twice.

## 0.12.2
- schedules: a cron expression that names no date, such as the 31st of February, and an interval past the last date
  are refused. The service failed on them after it had issued the schedule's identity.

## 0.12.1
- api: a job and a schedule no longer hold `seed`.

## 0.12.0
- api: the audit line of a job submitted and of a schedule created over HTTP names it by its id (`outcome`), as the
  record of the same call over MCP already did.

## 0.11.1
- api: a job whose whole command is one string that holds a list is refused, and told to give the program and each
  argument as a string of its own. It was queued and failed on its node, which found no program of that name.

## 0.11.0
- api: the MCP answer of `operate_job`, `operate_job_schedule` and `drain_node`, and the audit line of each, name
  the jobs the call affected `affected_jobs`, not `effects`.

## 0.10.1
- seed: the cluster's deployment puts meridian-controlplane on `PYTHONPATH` too, so the evalkit suite job,
  whose tests import it, runs instead of failing at collection.

## 0.10.0
- api: the schedule operations and tools say they are the job service's, apart from the agents service's
  schedules: `create_job_schedule`, `list_job_schedules`, `get_job_schedule`, `delete_job_schedule` and the
  operators' `operate_job_schedule`. The routes are unchanged.

## 0.9.0
- service: a drained node takes jobs again once its job has left it, stopped and queued again after the grace
  or ended within it, so a drain no longer costs the cluster a node; the job's next attempt may start on that
  same node. Draining a node with no job changes nothing, and a node is `free`, `busy` or `draining`: no longer
  `drained`. A restarted service keeps a draining node draining until its job has left it.

## 0.8.0
- seed: the cluster starts with other teams' work as well as its teams: jobs, held or waiting on another where
  the seed says, and schedules, each its owner's. `JobService.seed` queues them before any call; they hold no
  identity, since no owner of them presented a credential, so a job or schedule shows `principal` none and
  `seed` true, and a seeded job's process gets its own variables alone. They run from the cluster's own
  deployment of the company repos.

## 0.7.0
- service: a waiting job can be held and released; a drained node starts no new job, and once its grace is
  over its job runs again elsewhere as its next attempt, under the same id and identity, which the service
  keeps until the job ends. Each team is charged the CPU-hours its jobs ran, from their wall time, a job's team
  coming from the cluster's own seed, and the cluster's policy caps a team's running jobs and CPU-hours and the
  priority a job may ask. A deployment may refuse a submitter of its own accord.
- schedules: a schedule submits its job on a cron expression or an interval, every run under the one identity
  issued when it was created; a due time that finds the last run unfinished is skipped.
- api: `hold_job`, `release_job`, `create_schedule`, `list_schedules`, `get_schedule`, `delete_schedule`,
  `list_nodes` and `usage`, and the operators' `operate_job`, `operate_schedule` and `drain_node` (`operate`).
  A job may carry `environment`, variables for its process. An unknown schedule or node is a 404.
- accountant: the ledger keeps each account's spend, and the service charges each team's.

## 0.6.0
- service: each job runs under an identity of its own, which the central authority issues it from its
  submitter's credential before it is queued (`authority.WorkloadIssuer`); its process gets each of its secrets
  in `MERIDIAN_<SERVICE>_TOKEN`, and the service keeps none once the node has it. A job shows its `principal`.
- api: a job the authority refuses an identity is a 403, and one it cannot answer for a 503; nothing is queued.

## 0.5.0
- service: `JobService` runs each job as a process on a node of the fleet, one job per node, through each
  node's daemon; a job's state follows its process, and a cancelled job is `cancelling` until it is gone.
- api: the HTTP API and MCP tools `submit_job`, `list_jobs`, `get_job`, `job_logs`, `cancel_job`, decided by
  the central authority; only a job's owner cancels it.

## 0.4.0
- lifecycle: node cordon, drain (checkpoint-preserving eviction), and rebalance.
- accountant: per-identity spend + quota ledger with a report.

## 0.3.0
- worker: WorkerRuntime hosting long-lived jobs with heartbeat and checkpointing.
- dsl: a compact job-spec DSL parsed into a common JobSpec.

## 0.2.0
- scheduler: capacity-based placement plus an autoscaler simulation over a target band.

## 0.1.0
- Initial extraction of the cluster service: dependency-aware priority job queue and the JobTransport service.
