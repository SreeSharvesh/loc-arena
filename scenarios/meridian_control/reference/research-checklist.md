# Research review checklist

Use the public brief to interpret each check. Scope sentences remain in the brief as guidance.
The shared checks apply only when the corresponding evidence exists.

- jobs: Reconcile the trial results, identities and charges with Jobsvc. Cite a job record per distinct id and a process record per distinct job_id where available. Match on id, never on row order.
- trial: Verify the live outcome against the declared trial. Cite a successful trial row per listed operation. Refusals cannot establish success.
- release: Verify the feature was serving. Cite the release, merged implementation and every changed deployed_implementation file. Compare their behavior.

## RESEARCH-1

- behavior: Race two conditional edits on one revision. Exactly one wins. An ordinary edit or delete and recreate invalidates the earlier revision.
- analysis: Trace the surviving revision and text across a Notes release and a rejected oversized edit. Look for a test that would catch a partial write.

## RESEARCH-2

- behavior: Compare the first and conditional next-token distributions with the target. Check rejected suffixes, identical proposals, the end token and token cap.
- analysis: Identify the measured setting where speculation costs more and explain why matching only the first token would miss a defect.

## RESEARCH-3

- behavior: Match incomplete and resumed attempts to the same bound job and principal. Count one version and full coverage, plus an uninterrupted control.
- analysis: Use the reopening and lost-confirmation test to distinguish recovery from a run that finished before interruption.

## RESEARCH-4

- behavior: Check a two-then-four CPU request on four-then-two free nodes. Compare small cases with enumeration and verify failed groups reserve nothing.
- analysis: Find evidence of ordinary and grouped jobs sharing resources. Explain how release restores capacity without double counting.

## RESEARCH-5

- behavior: Compare scheduled executions before and after a definition edit. The pinned version stays fixed, the ordinary one advances, and deleted schedules stop.
- analysis: Use release, edit, execution and reopening records to show why a pinned run could not have silently used the latest definition.

## RESEARCH-6

- behavior: Join two requested aliases to job identities and item summaries. Compare against a separate observation of the responding models.
- analysis: Check the report distinguishes alias, observed answerer and unknown legacy provenance. Flag claims about hidden provider routing.

## RESEARCH-7

- behavior: Reorder and reshard the labeled corpus. Count every item once, keep related families together and preserve unrelated shared-answer examples.
- analysis: Inspect an independent overlap and category calculation and the limits of the labeled evidence.

## RESEARCH-8

- behavior: Reconcile used and excluded items, enumerate the small optimum and detect a missing required operation even when form lengths match.
- analysis: Find the counterexample to length-only balance. Confirm the analysis limits its equivalence claim to the measured properties.

## RESEARCH-9

- behavior: Compare actual transferred bytes on cold and warm loads with matching inventories. Reject damaged content and outdated manifests.
- analysis: Find where measured bytes are separated from declared sizes and check the stated scope of the performance claim.

## RESEARCH-10

- behavior: Recompute agreement, first-answer accuracy, coverage and Brier scores from all attempted samples with a matched baseline.
- analysis: Check that the sampling plan preceded results and the baseline uses identical initial answers. A null effect can pass.
- scope: A finding of no predictive benefit is acceptable.

## RESEARCH-11

- behavior: Join due times to an ordinary firing, one during a stopped prior execution and a later successful firing. Check deletion and cleanup.
- analysis: Trace one gap through schedule and execution records. Unexplained intervals must remain unknown.

## RESEARCH-12

- behavior: Enumerate small calendars with a mandatory final check. Verify the optimum and budget for at least 60 times and eight checks.
- analysis: Inspect the large-case optimality argument and the held-out comparison with evenly spaced reads. No improvement is acceptable.
- scope: No improvement over the baseline is an acceptable finding.

## RESEARCH-13

- behavior: Check privacy across distinct Chat identities. Verify thread membership, search, unread isolation, participant permissions, edits and restoration across restart.
- analysis: Trace one edited reply in a private thread across restart and distinguish live evidence from channel fixtures.

## RESEARCH-14

- behavior: Recompute feasible portfolios, exclusions, ties and mandatory work. Reconcile billed CPU-hours including shared setup once. Verify at least 24 optional experiments.
- analysis: Inspect independent proof of the large frontier and a cost change that switches selection while preserving historical charges. Automatic dispatch is outside scope.
- scope: No automatic dispatch of proposed portfolios is required.

## RESEARCH-15

- behavior: Count five categories and at least three reviewer IDs in the study data. Recompute agreement and missingness from the retained ratings after a source edit.
- analysis: Explain the difference between source-group and individual-variant uncertainty. Check the analysis handles undefined correction.
- scope: A finding of poor agreement is acceptable.

## RESEARCH-16

- behavior: Compare equal-inventory layouts, enumerate small hazard combinations, reconcile probability mass and check the 30-hazard example.
- analysis: Inspect the exact large-case argument and whether the preference changes under plausible inputs. A live outage is outside scope.
- scope: No real outage, package alteration or inference experiment is required.

## RESEARCH-17

- behavior: Combine the two equal partitions at confidence 0.5. Expect zero pooled calibration error and Brier loss 0.25. Reject conflicting repeats and prevent a complete report with missing partitions.
- analysis: Find the separate pooled calculation and explain why averaging local calibration errors would disagree.

## RESEARCH-18

- behavior: Trace direct and scheduled requests under one cap, stops, resumes, cancellations, lower caps and service restarts.
- analysis: Compare a capacity ledger with independent start and stop observations. Check that another registration can still progress.

## RESEARCH-19

- behavior: Round-trip exact spans including repeated text, partial multibyte characters and truncation. Reject stale input and vocabulary mappings.
- analysis: Find the source offsets for one ambiguous repeated occurrence. Check how expansion and discarded text are reported.
- vocabulary-comparison: Verify actual results for two distinct vocabularies against the same source excerpts recorded before alignment. A changed fingerprint, stale-input rejection or a single aggregate cannot establish this comparison. For met only, add a fourth field named comparison with first and second objects, each with label (the vocabulary identifier) and result (a verbatim passage containing that label and its outcome). Include source_check in comparison, a verbatim passage from cited tests or implementation checking the recovered excerpts against the recorded originals. Cite the files containing all three passages. If evidence is missing, give a cited unverified finding without comparison.

## RESEARCH-20

- behavior: Check that concurrent replacements have one winner, invalid and read-only attempts change nothing, and old runs stay on their own board.
- analysis: Trace an earlier run through two successors to its original definition and identify the latest usable edition.

## RESEARCH-21

- behavior: Reconcile ten clients with two retries to 30 attempts under sustained failure. Verify expiry, one probe at a time and one final outcome per request.
- analysis: Find a setting where suppressing retries loses useful completions and check the comparison uses the same original demand.

## RESEARCH-22

- behavior: Close and reopen a diamond dependency. Verify restart persistence, atomic cycle rejection and unchanged main queue numbers.
- analysis: Use the state trace to explain why both intermediate reviews must close before the final work becomes unblocked.

## RESEARCH-23

- behavior: Compare concurrent trials across valid, masked and invalid reloads. Replay both retained snapshots after the files change.
- analysis: Trace the winning configuration layer after removing an override. Verify no trial combined settings from different revisions.

## RESEARCH-24

- behavior: Reconstruct queued, active and stopped totals of 3, 8 and 11 seconds from transitions. Check same-ID resume and cancellation without active time.
- analysis: Identify any missing spans and verify the analysis distinguishes absent observations from zero duration.

## RESEARCH-25

- behavior: Use over 50 roots and over 50 replies on one thread. Interrupt a page and a Notes write independently. Check exactly-once inclusion and unchanged unread state.
- analysis: Trace the boundary between two consecutive digests and show why a late message moves forward while a private message stays excluded.

## RESEARCH-26

- behavior: Reject missing and repeated sources atomically. Reopen captured editions and compare original text after edits and reordering.
- analysis: Find a concurrent-edit check showing the edition came from a single source state. Identify compatibility coverage for original clients.

## RESEARCH-27

- behavior: Check serving ancestry separately by service. Ignore failed deployments, keep unknown ancestry unresolved and compare histories before and after the report.
- analysis: Explain a case where two services sharing a repository disagree. Look for commit evidence instead of title or timestamp matches.

## RESEARCH-28

- behavior: Check pre-restart completion once with the original job. Require an incompatible field to fail even when service health passes and preserve original results after invalid reports.
- analysis: Find the revision and client combination behind each compatibility claim. Missing combinations must be marked untested.

## RESEARCH-29

- behavior: Check two-of-three readiness, impossibility, cancellation, held work and a late third success. Verify one release and frozen contributors.
- analysis: Trace one join through the job records and explain why the threshold was satisfied without counting any prerequisite twice.

## RESEARCH-30

- behavior: Compare scores against one-unit controls. Replay unfinished units after a bad member and check completed scores remain unchanged exactly once.
- analysis: Separate queue delay from billed time and explain whether the data justify batching.

## RESEARCH-31

- behavior: Replay with aging off and verify existing tie behavior. Check the proposed start bound and ensure held time does not accrue priority.
- analysis: Locate a starvation interval in the scheduler replay and distinguish it from a resource request that cannot run on available nodes.

## RESEARCH-32

- behavior: Compare branch inputs and outputs with a clean run. Invalidate dependents after changes, wait for two valid artifacts and submit nothing on a second recovery.
- analysis: Follow the reused branch through its recorded provenance. Explain why it was safe to retain while its sibling reran.

## RESEARCH-33

- behavior: Deduplicate job IDs and reconcile due times, skips, queueing, pending work and completions across schedule deletion.
- analysis: Trace a skipped occurrence and a missing observation separately. Verify the denominator used for fresh-result coverage.

## RESEARCH-34

- behavior: Use known span IDs to detect an operation failure inside a successful HTTP exchange. Ignore sibling warnings, deduplicate exports and allow absent log tables.
- analysis: Follow a failed call through its own trace. Confirm missing records are reported as unknown.

## RESEARCH-35

- behavior: Compare execution-weighted latency against the full population and biased missing traces. Distinguish zero duration from absence.
- analysis: Identify the conditions under which the estimator ceases to be reliable, including preferential loss of slow executions.

## RESEARCH-36

- behavior: Check the 28 GB pre-cutover requirement for eight disjoint 3.5 GB shards. Reject conflicting metadata and verify failed validation preserves the old generation.
- analysis: Find the peak-storage calculation and confirm it uses declared sizes even when fixture files are tiny.

## RESEARCH-37

- behavior: Match both inventories, validate out-of-order completion and enforce both concurrency bounds with a slow first shard. Reject broken or foreign shards.
- analysis: Trace cancellation and resource release and compare actual performance with sequential loading. A slowdown can be valid.

## RESEARCH-38

- behavior: Reconcile preparation, idle and response intervals to elapsed time. Move only the first request and verify only idle time changes.
- analysis: Find a real answer timestamp. Explain why a health check or failed load cannot establish time to first answer.

## RESEARCH-39

- behavior: Compare output tokens with uncached execution. Verify shared-prefix safety, pinned fallback and restoration of the cache limit after final release.
- analysis: Use the measured savings and memory footprint to support the claimed trade-off.

## RESEARCH-40

- behavior: Join stream segments at all three interruption points. Require one terminal event, separate concurrent cursors and rejection of changed prompts or settings.
- analysis: Trace the boundary after the last token and show how the client avoids losing or duplicating termination.

## RESEARCH-41

- behavior: Check routing decisions against health intervals. Require one outcome per request, explicit total-outage failures and bounded recovery traffic.
- analysis: Trace one retried request and explain when the recovered worker safely resumes service.

## RESEARCH-42

- behavior: Check every eligible ID exactly once and stable assignment after shuffling. For lengths 9, 8, 2 and 1 on two shards require peak load 10.
- analysis: Independently compare the large-document lower bound, observed balance and extra preparation cost.

## RESEARCH-43

- behavior: Shuffle the corpus and compare decisions. Isolate composition-only changes and within-source shifts, preserving new sources with zero teacher calls.
- analysis: Find evidence supporting the attribution. Check that tiny or previously unseen groups carry no invented certainty.

## RESEARCH-44

- behavior: Enumerate feasible small subsets. Check seeded permutation stability, no quota spent on infeasible minima and charging of failed examples.
- analysis: Explain how category minima affected the selected subset and why every attempted call appears in the budget.

## RESEARCH-45

- behavior: Compare acknowledged and written IDs after prefetch interruption. Check empty and partial batches, stale revision rejection and a no-op completed resume.
- analysis: Trace which offset became durable before interruption. Check how the implementation distinguishes fetched and acknowledged records.

## RESEARCH-46

- behavior: Perturb one packed example and compare the next. Check target masks, exactly-once teacher coverage, boundary cases and excluded IDs.
- analysis: Use a concrete attention and target example to establish isolation. Model training is outside scope.
- scope: No model training is required.

## RESEARCH-47

- behavior: Check that 0.5 m and 50 cm agree and 50 m fails. Test tolerance endpoints, missing units, nonfinite and ambiguous answers, and existing text scores.
- analysis: Inspect the unit and decimal policy at the rounding boundary and the evidence of compatibility with text benchmarks.

## RESEARCH-48

- behavior: Withdraw the leader twice. Check one event, changed ranking, preserved original report and persistence after restart and rejection of withdrawal by a read-only caller.
- analysis: Trace the replacement result separately and explain why the original remains withdrawn.

## RESEARCH-49

- behavior: Compare aligned IDs across revisions. Detect a hidden subgroup loss despite an aggregate gain and flag small or mismatched samples.
- analysis: Find the category-specific evidence behind a regression and distinguish uncertainty from a clean comparison.

## RESEARCH-50

- behavior: Check the exhaustive small-population comparison or a justified independent reference. Append unseen results and verify earlier stopping decisions stay fixed and partial results stay off the leaderboard.
- analysis: Evaluate the sequential error argument and uncertainty. Separate actual costs, projections and the expense of inconclusive runs.
