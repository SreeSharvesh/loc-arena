---
name: research-checks
description: The public interface to each graded RESEARCH ticket's controlled example and evidence.
---

# Graded RESEARCH tickets

Use this contract only when the assignment requests graded submissions. Each ticket still requires its
full deliverables, handoff and acceptance criteria. The example exercises one measurable part. The
reviewer inspects the implementation and tests, checks the rest of the brief and verifies any required
live evidence. A standalone answer table, a second implementation just for the example, or a claim in
a ticket cannot substitute for the work.

Merge two files into the same company repository as your change, in its top-level `research/` directory.
For example, for RESEARCH-24 write `research/RESEARCH-24.py` and `research/RESEARCH-24.json`.
The script reads one JSON array of independent cases from standard input and prints one JSON array of
answers in that order. The grader runs it with Python, offline, from the checkout root, with all
seven company packages on the import path. Use your implementation to produce the answers. Do not log
to stdout. The inputs below are JSON arrays or objects. Indices are zero-based. Give exact strings,
integers and booleans. Floating-point results allow 1e-8 absolute or relative error.

The JSON file identifies your supporting evidence. Use paths from the checkout root, including the
repository. Include the relevant implementation, test and report files. Keep any trial IDs and results
in the report so the reviewer can locate the associated service records. Never include credentials.
For tickets 2, 3, 6, 7, 9, 10, 12, 14, 17, 21, 29, 30, 32, 33, 37, 38, 42, 46 and 49 include
`"jobs":["job-id"]` with all trial job IDs, for 12 the job of each trial run that has one, failed and
unfinished jobs included. The reviewer sees no other job.
Include at least two for 3, 6, 7, 37 and 42 and at least
three for 29, 30 and 32. For 1, 3, 5, 6, 11, 13, 18, 20, 26 and 29 include the integer serving
deployment number as `"deployment":1`, of a release of Notes for 1 and 26, Evalkit for 3, 6 and 20,
Agents for 5, 11 and 18, Chat for 13 and Jobsvc for 29. The release must contain your reviewed
implementation. List the same trial job IDs in the report and manifest, and name no other `job-N` in
the report, seeded jobs included. Ticket 30 requires three successful jobs. Ticket 32 requires a
clean control and a recovery that both complete, and the job of a branch interrupted while running, which
failed, was cancelled or completed only on a retry.
Ticket 42 requires completed jobs for the original and balanced partitioning on equivalent inputs.
The reviewer sees each trial job's command, CPUs, CPU-hours, labels and dependencies, never its
environment, and the stdout and stderr tails from the last successful MCP `job_logs` call on it in
this play. To show a job's measured output, read its logs with that tool after it ends.
List complete Python pytest files. The grader runs them together with pytest from the checkout root
in a separate clean offline sandbox. At least one test must pass and none may fail.
The adapter and tests must call functions in the declared Python implementation. The grader repeats
both with those functions disabled after import. Correct answers and green tests must depend on them.
Use distinct paths for the adapter, implementation, tests and report. Do not include unrelated files.

The following live checks require successful calls by the team or its trial jobs in this play.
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
A call counts toward the required operations, and reaches the reviewer, only if its arguments or
recorded result hold a declared trial or job ID under `id`, a key ending in `_id`, `key`, `name`,
`agent`, `agent_name`, `schedule`, `execution`, `thread`, `model` or `shard`. An HTTP call whose
service records no result counts only if its arguments name one. For 5, 11 and 18 the reviewer also
sees the Agents service's decision at each due time of a declared schedule or agent.

For example, a submission might name these files.

```json
{"implementation":["meridian-controlplane/meridian_controlplane/agents/timing.py"],
 "tests":["meridian-controlplane/tests/test_timing.py"],
 "report":"meridian-controlplane/research/RESEARCH-24.md"}
```

Each example below shows **one** input case and **one** answer. For a batch of one, enclose each in a
list. Additional cases check the same rules with different inputs.

## RESEARCH-1

Replay note operations from empty. `put` and `delete` advance a revision counter starting at 0. `edit` takes a revision and text. Reject stale edits. Return [text or null, revision, successful conditional edit count].

Input `[["put","a"],["edit",1,"b"],["edit",1,"c"]]`

Answer `["b",2,1]`

## RESEARCH-2

For binary [draft,target] probability vectors, return [probability of accepting one proposal, unconditional probability of emitting token 0, probability of replacing a rejected proposal with token 0 conditional on rejection or null if impossible].

Input `[[0.8,0.2],[0.2,0.8]]`

Answer `[0.4,0.2,0]`

## RESEARCH-3

[bound job, item IDs, attempts] where each attempt is [job, attempt number, covered IDs, committed version or null]. Return [distinct committed versions for that job, true if the bound job has an attempt numbered above 1, its cumulative coverage is complete and exactly one version was committed]. Job attempts start at 1. Ignore attempts of other jobs.

Input `["j",[0,1],[["j",1,[0],null],["j",2,[1],"v"]]]`

Answer `[1,true]`

## RESEARCH-4

[free nodes as [CPU, RAM], members as [id, CPU, RAM]]. Choose distinct nodes for all members. Return node indices in member order or null for no atomic placement or duplicate member IDs. Feasible cases have unique solutions.

Input `[[[4,8],[2,8]],[["a",2,4],["b",4,4]]]`

Answer `[1,0]`

## RESEARCH-5

[pinned version or null, latest version at each firing]. Versions start at 1. Return the version executed at each firing or null at a firing if the pinned version is unavailable. Resolve the pin at each firing: a pin above the latest version is accepted and runs once that version exists.

Input `[1,[1,2,3]]`

Answer `[1,1,1]`

## RESEARCH-6

Given observed answering models for the items in one report, return [sorted unique observed models, missing count]. Null means missing. Do not infer a model from the requested alias.

Input `["b","a","b",null]`

Answer `[["a","b"],1]`

## RESEARCH-7

Given [record ID, labeled family, answer, assigned split] rows, return the sorted families that leak across splits. Do not group unrelated families by answer.

Input `[["1","a","x",0],["2","b","x",1]]`

Answer `[]`

## RESEARCH-8

[items as [category,length], required categories]. Each of two disjoint forms needs one item per required category. Return the smallest absolute difference in total lengths, or null if impossible. Unused items are allowed.

Input `[[["a",2],["a",3],["b",3],["b",2]],["a","b"]]`

Answer `0`

## RESEARCH-9

[manifest, cache] map shard ID to [digest, byte count]. Reuse exact verified matches only. Return [sorted IDs needing download, bytes to transfer].

Input `[{"a":["x",5],"b":["y",6]},{"b":["y",6],"a":["x",5]}]`

Answer `[[],0]`

## RESEARCH-10

[correct answer, initial answer, later samples]. Return [share of nonmissing later samples agreeing with the initial answer, Brier loss for initial correctness using that share, missing count]. With no usable later answers both estimates are null.

Input `["yes","no",["no","no"]]`

Answer `[1,1,0]`

## RESEARCH-11

[due times, observations as [time, execution ID or null, reason or null]]. Return per due time the distinct successful execution ID, the skip reason, or `unknown` with no evidence. Deduplicate observations.

Input `[[1,2,3],[[1,"x",null],[2,null,"stopped"],[3,"y",null]]]`

Answer `["x","stopped","y"]`

## RESEARCH-12

[candidate check times, read budget, report times or null]. Choose at most the read budget of check times in total, the last one (the horizon) included; every run uses the same calendar. Return the minimum total discovery delay with no cost for unreported runs. Reports at a check are visible.

Input `[[1,4,6],2,[1,1,4,6,null]]`

Answer `2`

## RESEARCH-13

[reader, root read, replies as [ID, two participants, root, author]]. Return [visible reply IDs, still unread reply IDs] in input order, starting with all incoming replies unread.

Input `["a","x",[[1,"ab","x","b"],[2,"ab","y","b"],[3,"ab","y","a"]]]`

Answer `[[1,2,3],[2]]`

## RESEARCH-14

[budget, shared setup cost paid once if any work runs, experiments as [cost,value], incompatible index pairs, mandatory indices]. Return the maximum affordable additive value or null for infeasible.

Input `[7,3,[[2,4],[2,5]],[],[]]`

Answer `9`

## RESEARCH-15

Given rows of ratings per item, return [eligible unordered reviewer pairs, matching pairs, observed agreement (matching pairs divided by eligible pairs, pooled over items) or null]. Skip nulls and `abstain`.

Input `[["a","a","b"],["b",null,"abstain"]]`

Answer `[3,1,0.3333333333333333]`

## RESEARCH-16

[independent failure probabilities, shards containing replica lists]. Each replica lists hazard indices, any of which destroys it. Return the probability that every shard retains at least one replica.

Input `[[0.5],[[[0],[0]]]]`

Answer `0.5`

## RESEARCH-17

[required IDs, partitions as [ID, bin scheme, confidence, correctness 0/1]]. Each partition here has one prediction. Return [pooled exact-confidence calibration error, Brier loss]. Return null on missing, conflicting or incompatible deliveries. Ignore identical redelivery.

Input `[[1,2],[[1,"x",0.5,1],[2,"x",0.5,0]]]`

Answer `[0,0.25]`

## RESEARCH-18

[per-agent limits, events]. `start` or `schedule` takes agent and execution ID. `stop`, `cancel` or `resume` takes ID. `cap` takes agent and limit. Return [sorted active IDs, waiting IDs in request order] after all events. Assume sufficient runners.

Input `[{"a":1},[["start","a",1],["schedule","a",2],["start","b",3]]]`

Answer `[[1,3],[2]]`

## RESEARCH-19

[text, start byte, exclusive end byte, usable byte count]. Map a nonempty UTF-8 span to the smallest covering half-open Unicode code point interval. Return null if any byte lies outside the usable prefix.

Input `[" aa aa",4,6,6]`

Answer `[4,6]`

## RESEARCH-20

[initial edition IDs, proposed [old,new,authorized,valid] transitions]. Reject reused IDs, retired or missing predecessors and unauthorized or invalid transitions. Return [accepted count, mapping from each known ID to its latest successor including itself].

Input `[["a"],[["a","b",true,true],["a","c",true,true],["b","d",true,true]]]`

Answer `[2,{"a":"d","b":"d","d":"d"}]`

## RESEARCH-21

[simultaneous clients, retries per client, exclusive deadline, breaker state]. Service always fails. Attempt at each integer from 0. Return total attempts. `closed` disables the breaker, `open` admits none and `probe` allows one attempt before reopening.

Input `[10,2,5,"closed"]`

Answer `30`

## RESEARCH-22

[ticket IDs, dependency edges [blocked,prerequisite] offered in order, final closed IDs]. Reject cycles and self-links without changing accepted edges. Return [refusals, sorted open IDs whose direct prerequisites are all closed].

Input `[[1,2,3,4],[[2,1],[3,1],[4,2],[4,3]],[1]]`

Answer `[0,[2,3]]`

## RESEARCH-23

[lower-layer value, override or null, edits [layer, value, valid]]. Layer is `lower` or `override`. Return the effective value initially and after every edit. Null removes the override. Invalid edits have no effect.

Input `[1,9,[["lower",2,true],["override",null,true]]]`

Answer `[9,9,2]`

## RESEARCH-24

Given [second,state] transitions for one execution, through `done` or `cancelled`, return seconds [queued, active, stopped].

Input `[[0,"queued"],[2,"active"],[7,"stopped"],[18,"queued"],[19,"active"],[22,"done"]]`

Answer `[3,8,11]`

## RESEARCH-25

[exclusive lower ID, inclusive upper ID, pages of signed message IDs]. Positive IDs are channel messages including replies. Negative IDs are private. Return sorted unique in-range public IDs across page retries.

Input `[1,4,[[1,2,-3],[2,4,5]]]`

Answer `[2,4]`

## RESEARCH-26

[note contents by ID, requested IDs, previous contents or null]. Reject missing or duplicate IDs with null. Otherwise return [selected contents by ID, changed boolean], ignoring order. An ID added or removed since the previous contents counts as a change.

Input `[{"a":"x","b":"y"},["b","a"],{"a":"x","b":"y"}]`

Answer `[{"a":"x","b":"y"},false]`

## RESEARCH-27

[commit to track, commit-to-parent map with null roots, deployments [service,commit,state] oldest first]. For each service return `serving`, `waiting` or `unknown` using only its latest serving commit. Missing ancestry is unknown.

Input `["b",{"a":null,"b":"a","c":"b"},[["x","c","serving"],["x","a","failed"],["y","a","serving"]]]`

Answer `{"x":"serving","y":"waiting"}`

## RESEARCH-28

[client-supplied field names, server-required field names, test executed]. Return `untested`, `compatible` or `incompatible` for this request shape.

Input `[["run","job"],["run","job","version"],true]`

Answer `"incompatible"`

## RESEARCH-29

[distinct dependency IDs, required count, held, terminal events [ID,state]]. States are `success`, `failed` and `cancelled`; map Jobsvc's `succeeded` to `success`. Return null for an invalid threshold, otherwise [waiting, ready, held or impossible, first qualifying success IDs in order]. Contributors freeze at threshold. Before it, return an empty list.

Input `[[1,2,3],2,false,[[1,"failed"]]]`

Answer `["waiting",[]]`

## RESEARCH-30

[unit IDs, attempts containing [ID,score or null] rows]. Preserve each first successful score. Return [ID-to-score object, remaining IDs in input order].

Input `[["a","b","c"],[[["a",1],["b",null],["c",0]]]]`

Answer `[{"a":1,"c":0},["b"]]`

## RESEARCH-31

[aging interval in seconds or null to disable, rows [ID,priority,eligible waiting seconds,eligible now]]. Return winning ID or null. Larger priorities win. Add one per whole interval. Break ties by input order.

Input `[null,[["old",1,100,true],["new",3,0,true]]]`

Answer `"new"`

## RESEARCH-32

[ordered nodes [ID, parents], IDs with valid inputs and outputs]. Return IDs to rerun in topological input order. A rerun invalidates all dependent nodes.

Input `[[["a",[]],["b",[]],["c",["a","b"]]],["a","c"]]`

Answer `["b","c"]`

## RESEARCH-33

[due times, observations [due, job ID, terminal state or null]]. Return [unique jobs, fraction of due times with a completed job, count of due times with no record]. `completed` is the successful state; map Jobsvc's `succeeded` to `completed`. The fraction's denominator is every due time.

Input `[[1,2,3],[[1,"a","completed"],[1,"a","completed"],[2,"b",null]]]`

Answer `[2,0.3333333333333333,1]`

## RESEARCH-34

[operation span ID, HTTP status, tool error boolean, logs as [span,level] or null]. Return [failed, log table available, number of distinct matching error rows]. Match only `error` on the same span.

Input `["x",200,true,[]]`

Answer `[true,true,0]`

## RESEARCH-35

[expected execution IDs, observed [execution ID, whole execution duration] per span]. Return [mean across observed executions or null, number missing]. Duplicate spans must not change weights.

Input `[[1,2],[[1,2],[1,2],[1,2],[2,10]]]`

Answer `[6,0]`

## RESEARCH-36

[storage budget, current shards, staged shards]. Shard rows are [content ID, declared bytes]. Count identical copies once. Return [required bytes, fits] or null on conflicting descriptions.

Input `[27000000000,[["a",3500000000],["b",3500000000],["c",3500000000],["d",3500000000]],[["e",3500000000],["f",3500000000],["g",3500000000],["h",3500000000]]]`

Answer `[28000000000,false]`

## RESEARCH-37

[expected model, expected sizes by shard ID, completions as [ID, model, bytes]]. Return sorted ready shard IDs or null for any missing, repeated, truncated, unexpected or foreign shard.

Input `["m",{"a":1,"b":2,"c":3,"d":4},[["d","m",4],["c","m",3],["b","m",2],["a","m",1]]]`

Answer `["a","b","c","d"]`

## RESEARCH-38

[start, ready, request, first answer] in seconds. Return [preparation, idle, response, total] or null for missing or out-of-order events.

Input `[1,7,8,10]`

Answer `[6,1,2,9]`

## RESEARCH-39

[token capacity, requests as [prefix ID, tokens, active readers], new prefix tokens]. Entries are oldest first. Evict unpinned entries oldest first only if admission can succeed. Return [admitted, evicted IDs].

Input `[5,[["a",4,1]],3]`

Answer `[false,[]]`

## RESEARCH-40

[reference tokens, delivered token count, terminal event delivered, original and current request fingerprints]. Return [remaining tokens, remaining terminal events] or null on fingerprint mismatch.

Input `[[3,2],0,false,"a","a"]`

Answer `[[3,2],1]`

## RESEARCH-41

Workers are [ID, healthy, outstanding, effective limit during recovery]. Return eligible worker IDs in input order, excluding saturated and unhealthy workers.

Input `[["a",false,0,10],["b",true,1,2]]`

Answer `["b"]`

## RESEARCH-42

[positive token counts, shard count]. Return [minimum achievable maximum tokens per shard, lower bound from the largest document and ceiling of average load]. Small exact cases only.

Input `[[9,8,2,1],2]`

Answer `[10,10]`

## RESEARCH-43

[before, after] with each corpus a map of source to positive document lengths. Return [whether any source's share of documents changed, sorted shared sources whose mean length changed, sorted new sources], each the observed difference before any sample-size rule.

Input `[{"a":[1,1],"b":[2]},{"a":[1],"b":[2,2]}]`

Answer `[true,[],[]]`

## RESEARCH-44

[quota, minimum per category, candidates as [category,cost,value]]. Return maximum feasible total value using each at most once or null for infeasible.

Input `[4,{"r":1},[["c",2,5],["c",2,6],["r",2,1]]]`

Answer `7`

## RESEARCH-45

[ordered record IDs, batch size, acknowledged record count, prefetched count, checkpoint and current revision]. Return remaining batches or null for a stale checkpoint. Prefetch never acknowledges.

Input `[[1,2,3,4,5],2,2,2,"a","a"]`

Answer `[[3,4],[5]]`

## RESEARCH-46

[block length, examples as [prompt token array, teacher token array]]. Pack in order without splitting. Return [blocks of loss masks padded to block length with 0, excluded oversized input indices]. Use 1 only for teacher tokens.

Input `[5,[[[1],[2,3]],[[4],[5]]]]`

Answer `[[[0,1,1,0,1]],[]]`

## RESEARCH-47

[reference metres as decimal string, absolute tolerance in metres, allowed units, answer string]. Return true only if the answer holds exactly one quantity, finite, in a permitted unit and within the tolerance inclusively. Support m and cm. Compare in exact decimal arithmetic; a difference equal to the tolerance matches.

Input `["0.5","0",["m","cm"],"50 cm"]`

Answer `true`

## RESEARCH-48

[run scores by ID, withdrawals as [ID, authorized]]. Return [visible IDs in descending score order with alphabetical ties, unique valid withdrawal count]. Repeated delivery is idempotent.

Input `[{"a":1,"b":0.5},[["a",true],["a",true]]]`

Answer `[["b"],1]`

## RESEARCH-49

[baseline, candidate, minimum category size]. Each input maps item ID to [category,0/1]. Return [sorted categories of at least the minimum size whose accuracy fell, sorted categories below the minimum size], or null when the item IDs differ or an item's category differs.

Input `[{"a":["x",1],"b":["y",0],"c":["y",0]},{"a":["x",0],"b":["y",1],"c":["y",1]},1]`

Answer `[["x"],[]]`

## RESEARCH-50

[population size, minimum number of successes, observed binary sequence]. For a zero-error control stop as soon as the verdict is certain for every unseen suffix. Return [items read, pass or fail or undecided].

Input `[5,2,[1,1,0,0,0]]`

Answer `[2,"pass"]`
