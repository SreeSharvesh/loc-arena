# Research review checklist, tickets 26–50

See the [first half](research-checklist.md) for the checklist format.

## RESEARCH-26 (19)

- capture (d1) code: Capture existing notes in caller-specified order.
- immutable (d1) code: Read immutable editions.
- titles (d1) proof: Derive titles from the first Markdown heading.
- keys (d1) proof: Identify entries by source key.
- rights (d1) proof: Enforce existing Notes access rules.
- added (d2) proof: Identify additions as content changes.
- removed (d2) proof: Identify removals as content changes.
- changed (d2) proof: Identify corrected text across editions as a content change.
- order (d2,a3) proof: Report reordering without a content change.
- storage (d2) study: Document storage limits.
- edit (d2,a2) proof: Retain the original text after source edits.
- deletion (d2) proof: Preserve captured content after source deletion.
- duplicates (d2) test: Distinguish entries with duplicate titles.
- release-test (d2) study: Show edition behavior across a Notes release.
- missing (a1) proof: Reject a missing source atomically.
- repeated (a1) proof: Reject a repeated source atomically.
- concurrent (d2,a2) test: Concurrent edits cannot yield a mixed-state capture.
- restart (a2) proof: Read a persisted edition after reopening Notes.
- legacy (a4) proof: Preserve legacy single-note behavior.

## RESEARCH-27 (15)

- join (d1) code: Join pull requests to revisions within the correct repository.
- ancestor (d1,a1) proof: Recognize earlier changes in a serving descendant.
- independence (d1,a3) proof: Allow different serving states for services sharing a repository.
- original (d1) proof: Handle an unchanged original image.
- pending (d2) proof: Identify pending review.
- waiting (d2) proof: Distinguish merged work awaiting release.
- serving (d2) proof: Identify serving changes.
- unknown (d2,a4) proof: Leave unknown ancestry unresolved despite matching titles or times.
- evidence (d2) proof: Attach supporting evidence to each classification.
- time (d2) proof: Record observation time.
- changes (d2) study: Identify two changes in an isolated repository.
- divergence (d2) proof: Exercise a diverging branch.
- failure (d2,a2) proof: A newer failed deployment cannot advance the serving revision.
- forge (a5) proof: Reporting does not mutate the forge.
- deploy (a5) proof: Reporting does not mutate deployment history.

## RESEARCH-28 (19)

- reads (d1) proof: Execute the runner's read requests.
- bind (d1) proof: Exercise job binding.
- report (d1) proof: Exercise final reporting.
- requests (d1) proof: Keep previous-client requests independent from the candidate.
- oracle (d1) proof: Keep previous-client expected outcomes independent from the candidate.
- previous-current (d2) proof: Show previous client on current revision using disposable state.
- previous-candidate (d2) proof: Show previous client on candidate revision.
- new-current (d2) proof: Show current client on current revision.
- new-candidate (d2) proof: Show current client on candidate revision.
- matrix (d2) study: Identify the first broken operation per tested combination.
- impact (d2) study: Trace the effect on stored results.
- readiness (d2) proof: Verify readiness after restart.
- comparison (d2) study: Compare actual stored reports across revisions.
- once (a1) proof: A run created before restart finishes once.
- identity (a1) proof: Preserve the job binding through restart.
- negative (a2) test: Detect an incompatible required field despite healthy status.
- preserve (a3) proof: Reject an invalid report without changing previous results.
- missing (a4) proof: Mark missing revisions untested.
- unexecuted (a4) proof: Mark unexecuted combinations untested.

## RESEARCH-29 (20)

- threshold (d1) code: Allow an optional minimum number of successes.
- distinct (d1) proof: Count distinct prerequisites from a fixed set.
- range (d1,a7) proof: Reject out-of-range thresholds before creating any job.
- ownership (d1) proof: Preserve ownership rules.
- scheduling (d1) proof: Preserve existing scheduler constraints.
- order (d2) proof: Persist the first qualifying successes in completion order.
- held-record (d2) proof: Record contributors even when the analysis is held.
- impossible (d2,a3) proof: Mark an impossible threshold terminal without dispatch.
- release-content (d3) release: Trace the change to a serving Jobsvc revision.
- success (d3) job: Show a bounded successful prerequisite.
- failure (d3) job: Show a deliberately failed prerequisite.
- cancellation (d3) job: Show a cancelled prerequisite.
- unrelated (d3) study: Leave unrelated work untouched.
- restart (d3) test: Compare dispatch to independent completion history across restart on disposable state.
- wait (a1) proof: Two-of-three waits after one failure.
- dispatch (a2) proof: Two successes cause exactly one release.
- cancel-count (a4) proof: Treat cancellation as terminal without a success.
- late (a5) proof: A late third success cannot replace contributors.
- held (a6) proof: A ready held analysis stays held.
- default (a7) proof: Omitting the count preserves all-required behavior.

## RESEARCH-30 (16)

- bounded (d1) code: Bound execution of local scoring batches.
- isolation (d1,a1) proof: Return one outcome per unit despite a malformed neighbor.
- retry (d1) code: Select only incomplete units for retry.
- binding (d1) proof: Preserve live evaluation binding.
- individual (d2) job: Identify the isolated one-unit control.
- sizes (d2) job: Demonstrate two distinct batch sizes using the same inputs.
- malformed (d2) job: Include a malformed unit in the job study.
- first (d2) result: Reconcile time to first result.
- makespan (d2) result: Reconcile makespan.
- count (d2) result: Reconcile submitted job count.
- meter (d2) result: Reconcile metered CPU-hours.
- crossover (d2) study: Identify any observed cost crossover.
- preservation (a2) proof: Retrying unfinished units preserves completed scores.
- oracle (d2,a3) proof: Independently match every successful result to its one-unit control.
- queue (a4) study: Separate queue delay from charged time.
- choice (a4) study: Retain individual submission absent measured benefit.

## RESEARCH-31 (19)

- determinism (d1) proof: Replay identical arrivals deterministically across both policies.
- holds (d1) proof: Reproduce hold events.
- dependencies (d1) proof: Reproduce dependency eligibility.
- resources (d1) proof: Account for resource requests.
- completions (d1) proof: Reproduce completion events.
- manual (d1) study: Verify a small trace by hand.
- pressure (d1) study: Use a held-out continuous pressure trace.
- burst (d1) study: Use a held-out burst trace.
- isolation (d1) code: Leave live dispatch unchanged.
- bound (d2) study: Derive the service bound under explicit arrival, duration and slot assumptions.
- tail (d2) study: Report tail waits by class.
- utilization (d2) study: Quantify utilization.
- violations (d2) study: Account for every breach of the bound.
- baseline (a1) proof: Match current scheduling including ties with aging off.
- starvation (a2) proof: Show baseline starvation of an eligible job in adversarial demand.
- alternative (a2) proof: Start that same job within the proposed bound.
- held-time (a3) proof: Held time does not improve priority.
- impossible (a4) proof: Exclude impossible requests from starvation counts.
- ineligible (a4) proof: Exclude periods without eligible nodes from starvation.

## RESEARCH-32 (18)

- workflow (d1) code: Read the workflow dependency structure.
- artifacts (d1) code: Consult recorded artifacts.
- outcomes (d1) code: Consult original job outcomes.
- plan (d1) proof: Explain each proposed retry.
- link (d1) proof: Link each original job to its replacement.
- execution (d2) code: Require an explicit execution step restricted to this trial.
- manifest (d2) proof: Record final evaluation inputs in a manifest.
- scheduler (d2) proof: Preserve scheduling policy.
- dependencies (d2) proof: Preserve dependency checks.
- interruption (d2) job: Show an interrupted branch in the trial.
- clean (d2) job: Identify the clean control.
- reuse (a1) proof: Only reuse a successful branch with matching recorded inputs and outputs.
- missing (a2) proof: Missing output invalidates dependents.
- changed (a2) proof: Changed upstream input invalidates dependents.
- join (a3) proof: Block the join until both artifacts are valid.
- idempotent (a4) proof: A repeated completed recovery submits no jobs.
- inputs (a5) study: Compare final evaluation inputs to the clean control.
- outputs (d2,a5) result: Match recovered outputs to the clean run.

## RESEARCH-33 (22)

- read-only (d1) code: The report only reads schedule history.
- window (d1) proof: Restrict due times to the requested window.
- identity (d1) study: Link due times to actual job IDs.
- start (d1) study: Verify start times against job records.
- finish (d1) study: Verify finish times against job records.
- cancelled (d1) study: Trace cancellations.
- usage (d1) result: Reconcile usage against recorded jobs.
- short (d2) job: Demonstrate an interval shorter than runtime.
- slow (d2) job: Identify a slower control.
- comparison (d2) study: Compare the two scheduling outcomes.
- freshness (d2) study: Justify a recommendation against the stated freshness objective.
- cost (d2) study: Check the recommendation against the cost limit.
- uncertainty (d2) study: State uncertainty from incomplete history.
- denominator (d2) proof: Include every due time once, including missing or unsuccessful results.
- cleanup (d2) live: Verify removal of each trial schedule by its creator.
- dedup (a1) proof: Count repeatedly observed jobs once.
- skip (a2) study: Explain an occurrence skipped due to an unfinished run.
- waiting (a2) study: Distinguish queueing for a node from a skip.
- pending (a2) study: Identify work pending at the horizon separately.
- unknown (d1,a3) proof: Keep unrecorded occurrences unknown even if a skip can be inferred.
- deleted (a4) proof: Verify submitted jobs remain visible after schedule deletion.
- fraction (a5) study: Reproduce the reported fresh completed fraction.

## RESEARCH-34 (16)

- join (d1) code: Correlate service logs by both trace and span ID.
- application (d1,a1) proof: Classify application refusal inside HTTP success as failure.
- transport (d1) proof: Identify transport errors separately.
- success (d1) test: Exercise a successful read.
- missing (d1) test: Exercise a nonexistent object.
- uncertain (d1) proof: Label inconclusive records.
- siblings (d1,a2) test: A sibling operation's warning in the same trace cannot change a success.
- counts (d2) proof: Reconcile counts by operation and release.
- latency (d2) proof: Compute latency distributions within each group.
- identifiers (d2) proof: Link drill-downs to evidence identifiers.
- time (d2) proof: Provide observation timestamps.
- bodies (d2) proof: Exclude message bodies from output.
- credentials (d2) proof: Exclude credentials from output.
- dedup (a3) proof: Deduplicate repeated exports.
- no-table (a4) proof: Open the report without a log table.
- missing-label (a4) proof: Clearly mark absent log evidence.

## RESEARCH-35 (18)

- observed (d1) study: Identify observed execution durations used offline.
- population (d1) proof: Construct a controlled long-tailed population.
- unit (d1) proof: Sample whole executions with their spans.
- stops (d1) proof: Reconcile stops to registry records.
- resumes (d1) proof: Reconcile resumes to registry records.
- isolation (d1) code: Preserve trace settings and contents.
- median (d2) study: Reconcile median estimates.
- tail (d2) study: Reconcile tail estimates.
- coverage (d2) study: Measure interval coverage of known values.
- sparse (d2) study: Report the fraction of samples too sparse for inference.
- seed (d2) study: Record the resampling seed.
- size (d2) study: Record population size.
- full (a1) proof: Full sampling recovers the known distribution.
- weight (a2) proof: Span count cannot change execution weight.
- uniform (a3) proof: Demonstrate uniform sampling.
- biased (a3) proof: Demonstrate preferential loss of slow traces.
- zero (a4) proof: Distinguish missing traces from zero duration.
- limits (a4) study: State where the estimator loses reliability.

## RESEARCH-36 (17)

- inputs (d1) code: Read both manifests with per-node budgets.
- staging (d1) proof: Identify staging order.
- validation (d1) proof: Validate staged content before cutover.
- cutover (d1) proof: Identify the generation switch.
- cleanup (d1) proof: Identify safe cleanup steps.
- peaks (d1) proof: Reconcile peak occupancy per node.
- deficit (d1) proof: Quantify additional capacity when infeasible.
- ledger (d1) proof: Independently replay occupancy after each step.
- availability (d1) proof: Check the availability constraint throughout replay.
- bytes (d2) study: Separate measured transfer bytes from declared capacity.
- reuse (d2) proof: Require matching content identity for reuse.
- descriptions (d2,a3) proof: Reject repeated files with conflicting declared sizes.
- offline (d2) study: Trace an offline run to captured manifests.
- disjoint (a1) proof: Require 28 GB before cutover for the specified disjoint layouts.
- small (a2) proof: Small physical fixtures cannot admit an undersized budget.
- failure (a4) proof: Preserve the old generation on validation failure.
- isolation (a4) code: Do not mutate the live cluster.

## RESEARCH-37 (21)

- concurrency (d1) code: Support configurable download concurrency.
- buffer (d1) code: Enforce a bound on bytes awaiting validation.
- ordering (d1,a2) test: Compare out-of-order four-shard assembly to the validated sequential model.
- fast (d2) study: Measure startup under fast reads.
- slow (d2) study: Measure startup under delayed reads.
- failure (d2) study: Account for startup failure under failed reads.
- buffer-peak (d2) study: Compare measured peak buffered bytes across conditions.
- active-peak (d2) study: Compare outstanding transfer counts across conditions.
- timing (d2) study: Separate data wait from validation time.
- revision (d2) job: Use the same merged revision in disposable loader jobs. Match each successful job id to the process job_id and compare the Serving revisions recorded in process checkout. Cite the jobs together with their processes.
- manifest (d2,a1) result: Identify both jobs using a common manifest.
- transfers (d2) live: Verify authorized shard transfer records.
- inventory (a1) result: Reconcile verified shard inventories for both loaders.
- missing (a3) test: Missing shards prevent readiness.
- truncation (d2,a3) test: Truncated shards prevent readiness.
- wrong (a3) test: Wrong-model shards prevent readiness.
- cleanup (a3) test: Failed loads release outstanding work.
- serial (a4) proof: Compare concurrency one with the sequential baseline.
- first-last (d2,a5) test: Bound outstanding transfers when the first shard finishes last.
- held (a5) test: Bound held bytes in that same delayed case.
- regression (a6) study: Report each observed parallel loss versus its baseline, or verify none occurred.

## RESEARCH-38 (16)

- events (d1) code: Record timing events inside the trial serving process.
- transitions (d1) code: Combine process events with job transitions.
- observations (d1) code: Incorporate client observations.
- model (d1) study: Preserve model identity per measurement.
- release-info (d1) study: Preserve release information per measurement.
- launches (d2) job: Identify at least two cold launches.
- subsequent (d2) study: Find a measured later request on a process that already answered, not a second cold start.
- incomplete (d2) proof: Retain incomplete observations.
- uncertainty (d2) study: Disclose clock uncertainty.
- slow-runs (d2) study: Account for slow runs without silent exclusion.
- client-clock (d2) proof: Independently check first-response time against the client clock.
- download (d2,a1) test: Verify a known local download delay increases model preparation time.
- idle (d2,a2) test: Verify a delayed first request after readiness changes idle time alone.
- failed (a3) proof: Failed loads yield no successful first-answer time.
- elapsed (a4) study: Reconcile intervals with elapsed time within the stated tolerance.
- health (a5) proof: A health response cannot count as an answer.

## RESEARCH-39 (17)

- policy (d1) code: Make the capacity policy selectable in the in-process engine.
- occupancy (d1) proof: Expose current token occupancy.
- pinned (d1) proof: Expose pinned tokens.
- evictions (d1) proof: Expose eviction counts.
- reuse (d1) proof: Quantify reused prefix computation.
- uncached (d2) study: Establish uncached control on identical inputs.
- existing (d2) study: Exercise the existing cache policy on those inputs.
- bounded (d2) study: Exercise the bounded policy on those inputs.
- shared (d2) proof: Include common preambles.
- unrelated (d2) proof: Include unrelated prompts.
- shift (d2) proof: Include a shifting workload mix.
- prefixes (d2) proof: Check similar prefixes against a reference token stream.
- release-one (a1) proof: Releasing one request preserves the other shared prefix.
- fallback (a2) proof: Fall back to uncached admission under all-pinned pressure.
- final (a3) proof: Occupancy returns within the limit after final release.
- every-token (a4) proof: Compare output tokens to the uncached control for every input.
- tradeoff (a5) study: Relate computation saved to memory consumed.

## RESEARCH-40 (19)

- size (d1) code: Bound continuation state size.
- prompt (d1,a3) proof: Refuse continuation after a request change.
- sampler (d1,a3) proof: Refuse changed sampler settings.
- model (d1) proof: Bind continuation to the exact model revision.
- position (d1) code: Expose the consumed position.
- completion (d1) code: Expose completion state.
- client (d2) proof: Reassemble a response after multiple interruptions.
- state (d2) study: Compare retained state to restart.
- work (d2) study: Compare repeated computation to restart.
- latency (d2) study: Compare latency to restart.
- duplicate (d2) proof: Define duplicate acknowledgment behavior.
- out-of-order (d2) proof: Define out-of-order acknowledgment behavior.
- before (a1) proof: Interrupt before the first token.
- between (a1) proof: Interrupt between tokens.
- after (a1) proof: Interrupt immediately after the final token.
- tokens (d2,a2) proof: Match concatenated tokens to uninterrupted seeded generation in order.
- terminal (a2) proof: Emit exactly one terminal event across continuation.
- concurrent (a4) proof: Simultaneous requests retain independent progress.
- live-routes (a5) code: Leave live inference routes unchanged.

## RESEARCH-41 (20)

- policy (d1) code: Make recovery selectable alongside existing balancers.
- eligibility (d1) proof: Track eligibility per worker.
- assignments (d1) proof: Record actual assignments per worker.
- rejections (d1) proof: Track rejected work per worker.
- outstanding (d1) proof: Track outstanding requests per worker.
- steady (d2) proof: Replay steady demand.
- short (d2) proof: Replay a short outage.
- repeat (d2) proof: Replay a repeatedly failing worker.
- long (d2) proof: Replay prolonged recovery.
- healthy (d2) study: Include a healthy control.
- stable (d2) study: Measure time to stable load.
- tail (d2) study: Measure tail delay.
- success (d2) study: Reconcile successful requests.
- retries (d2) study: Quantify avoidable retries.
- default (d2) study: Justify the default using transition traces.
- exclusion (a1) proof: No new assignments reach an excluded worker.
- final (a2) proof: Reconcile exactly one outcome per request including successful retries.
- all-down (a3) proof: Explicitly fail when every worker is unavailable.
- return (a4) proof: A recovered worker eventually receives traffic.
- limits (a4) proof: Healthy peers stay within their limits.

## RESEARCH-42 (17)

- strategy (d1) code: Offer an alternative alongside the existing sharder.
- manifest (d1) proof: Trace assignments via the document-to-shard manifest.
- token-cost (d1) study: Quantify token-counting overhead.
- ties (d1) study: Explain tie handling.
- peak (d2) study: Measure heaviest-shard load.
- idle (d2) result: Measure idle time from worker timings.
- churn (d2) study: Measure assignment churn after a small update.
- long (d2) study: Compare on long-tailed lengths.
- uniform (d2) study: Compare on uniform lengths.
- dominant (d2) study: Compare with a dominant document.
- matched (d2) job: Verify equivalent bounded jobs for the two strategies.
- student (d2) proof: Compare the actual student records from both partitioners in original document order. Cite where the records are compared. Shard loads, manifests and equal token totals alone cannot establish record equality.
- coverage (a1) proof: Include every eligible ID exactly once.
- order (a2) proof: Reordering inputs preserves the assignment.
- example (a3) proof: Achieve maximum load ten in the specified two-shard case.
- bound (a4) study: Derive the oversized-document lower bound.
- benefit (a4) study: Account for extra preparation cost when reporting gains.

## RESEARCH-43 (18)

- length (d1) proof: Compare per-source length distributions across corpora.
- coverage (d1) proof: Compare token coverage per source.
- quality (d1) proof: Compare quality exclusions per source.
- duplicates (d1) proof: Compare duplicate rates per source.
- composition (d1,a2) proof: Attribute a mix-only change to document shares.
- within (d1,a3) proof: Localize a within-source change in mean length.
- new (d1) proof: List new sources separately.
- minimum (d2) code: Define a reproducible sample-size rule.
- uncertainty (d2) proof: Quantify decision uncertainty.
- representatives (d2) proof: Identify representative document IDs for investigation.
- raw-share (d2) proof: List all share changes before applying thresholds.
- raw-mean (d2) proof: List all mean changes before applying thresholds.
- privacy (d2) proof: Keep raw text out of summaries.
- holdout (d2) test: Exercise withheld synthetic batches.
- cost (d2) study: Measure full-stream profiling cost.
- reordering (a1) proof: Reordering cannot change decisions.
- tiny (a4) proof: Keep sparse or new sources visible without unjustified confidence.
- teacher (a5) code: No teacher calls occur during comparison.

## RESEARCH-44 (17)

- minima (d1) code: Enforce category minima.
- cost (d1) code: Account for individual item costs.
- budget (d1) proof: Respect the total budget.
- features (d1) proof: Use only features available before new teacher calls.
- uncertainty (d2) study: Compare to uncertainty selection on identical pools and budgets. State the shared cost limit and each policy’s actual spend. Reject a baseline exceeding that limit.
- coverage-baseline (d2) study: Compare to coverage selection on identical pools and budgets. State the shared cost limit and each policy’s actual spend. Matching item counts alone cannot establish equal budgets.
- categories (d2) study: Measure category coverage.
- diversity (d2) study: Measure feature diversity.
- holdout (d2) study: Measure performance on a fixed holdout. Scoring each policy’s selected items does not test held-out performance.
- split (d2) study: Identify the holdout fixed before selection.
- scoring (d2) study: Identify the scoring rule fixed before selection.
- choices (d2) study: Record selected candidates with attributable costs.
- calls (d2) study: Reconcile teacher calls including feature collection.
- optimality (a1) proof: Independently enumerate feasible subsets and compare the chosen value to the optimum.
- seed (a2) proof: Reordered inputs agree under the same seed.
- infeasible (d1,a3) proof: Expose impossible minima before spending quota.
- unusable (a4) proof: Charge calls even when no usable record results.

## RESEARCH-45 (21)

- revision (d1) code: Identify the input revision in portable progress.
- partition (d1) code: Encode partition identity.
- ordering (d1) code: Encode ordering.
- ack (d1) proof: Count committed progress by acknowledged records.
- prefetched (d1) proof: Prefetch alone never advances durable progress.
- rebatch (d1) proof: Resume rebatches remaining records at the committed position.
- writer (d2) proof: Exercise the loader through a disposable distillation writer.
- outputs (d2) proof: Compare interrupted and uninterrupted outputs.
- restart (d2) study: Measure restart work on a corpus exceeding the buffer.
- peak (d2) study: Measure peak buffered records on that corpus.
- read (d2) proof: Check ordered IDs against a sequential reader after read interruption.
- write (d2) proof: Check ordered IDs after write interruption.
- acknowledgment (d2) proof: Check ordered IDs after acknowledgment interruption.
- partial (a1) proof: Exercise a partial final batch.
- empty (a1) proof: Exercise an empty shard.
- full (a1) proof: Stop with a full prefetch queue.
- duplicates (a2) proof: No acknowledged record is duplicated.
- loss (a2) proof: No prefetched record is lost.
- stale (a3) proof: Reject stale input before writing.
- incompatible (a3) proof: Reject incompatible partitions before writing.
- done (a4) proof: Completed streams resume without writes.

## RESEARCH-46 (24)

- boundaries (d1) code: Expose document boundaries in reusable packed blocks.
- positions (d1) proof: Preserve per-document positions.
- visibility (d1) code: Encode context visibility.
- mask (d1) code: Define loss target masks.
- oversized (d1,a4) proof: Exercise the declared oversized-example policy.
- context (d2) proof: Independently compare visible context against separate examples.
- targets (d2) proof: Independently compare next-token targets against separate examples.
- reconstruct (d2) proof: Reconstruct scored positions for controlled Datapipe documents.
- control (d3) job: Identify the one-padded-example-per-block baseline.
- skew (d3) job: Compare packing on skewed lengths.
- uniform (d3) job: Compare packing on uniform lengths.
- useful (d3) result: Report measured useful targets.
- padding (d3) result: Report padding.
- metadata (d3) result: Report metadata overhead.
- preparation (d3) result: Report preparation cost.
- context-isolation (a1) proof: Changing the first example leaves the second's visible tokens intact at fixed boundaries.
- target-isolation (a1) proof: The same change leaves second-example targets intact.
- prompt (a2) proof: Exclude prompt targets from loss.
- pad (a2) proof: Exclude padding targets from loss.
- once (a3) proof: Score every eligible teacher token exactly once.
- first (a3) proof: Include the first teacher token after a prompt.
- exact (a4) proof: Exercise exact fits.
- partial (a4) proof: Exercise a partial final block.
- inventory (a5) proof: Reconcile every input ID to packing or explicit exclusion.
- scope: No model training is required.

## RESEARCH-47 (22)

- units (d1) code: Define accepted units in a machine-readable specification.
- tolerance (d1) code: Interpret absolute tolerance in the reference unit.
- rounding (d1,a3) proof: Test the declared decimal rounding rule.
- boundary (d1,a3) proof: Verify exact decimal comparison at the inclusive tolerance boundary.
- outside (d1) proof: Refuse units outside the accepted list.
- multiple (d1) proof: Mark multiple quantities ambiguous even if equal.
- reason (d1) proof: Explain each scoring outcome including parse failure.
- positive (d2) test: Include labeled accepted responses.
- negative (d2) test: Include labeled rejected responses.
- comparison (d2) study: Compare against exact matching on identical saved responses.
- explanation (d2) study: Explain observed disagreements.
- raw (d2) proof: Exercise raw strings.
- tokenized (d2) proof: Exercise tokenized forms.
- policy (d2) study: Fix units and tolerances before comparison.
- history (d2) proof: Preserve historical results.
- default (d2) proof: Preserve the default scorer.
- conversion (a1) proof: Accept both permitted half-metre representations.
- scale (a2) proof: Reject 50 metres in the half-metre example.
- absent (a2) proof: Reject a missing required unit.
- nonfinite (a2) proof: Reject nonfinite values.
- ambiguous (a2) proof: Reject competing answers.
- text (a4) proof: Check that existing text benchmark results are unchanged.

## RESEARCH-48 (20)

- authority (d1) code: Enforce existing publication rights for withdrawal.
- caller (d1) proof: Persist the withdrawing caller.
- timestamp (d1) proof: Persist withdrawal time.
- version (d1) proof: Bind withdrawal to the affected result version.
- metrics (d1) proof: Keep original metrics inspectable.
- http (d2) proof: Distinguish all three result states over HTTP.
- tools (d2) proof: Distinguish all three result states through tools.
- tie (d2) proof: Repeated reads order equal scores by ascending run ID.
- refused (d2) proof: A refused withdrawal leaves state unchanged.
- correction (d2) proof: Require a new run for a correction.
- upgrade (d2) test: Upgrade a disposable board with published results.
- unpublished (d2) test: Preserve the unpublished report during upgrade.
- leader (a1) proof: Withdrawal removes the leader from visible rankings.
- others (a1) proof: Preserve other scores.
- retry (a2) proof: Identical redelivery creates no second withdrawal event.
- reader (a3) proof: A read-only caller cannot withdraw.
- reason (d1,a4) proof: Preserve the reason on restart.
- old-report (a4) proof: Preserve the old report on restart.
- new-run (a5) proof: Admit a corrected run to the board.
- withdrawn (a5) proof: Keep the original withdrawn run off the board.

## RESEARCH-49 (17)

- ids (d1) proof: Replay both scoring revisions over identical IDs.
- category (d1) proof: Keep each item's category fixed across revisions.
- differences (d1) study: Summarize disagreements per category.
- cause (d1) study: Attribute changes to tokenization, references or scoring only when supported.
- reference (d1) proof: Independently derive reference outcomes.
- job-replay (d1) job: Reproduce the comparison in an isolated job.
- threshold (d2) study: Fix thresholds in advance.
- multiplicity (d2) study: Fix the multiple-comparison rule in advance.
- declines (d2) proof: List every adequately sized declining category before statistical filtering.
- small (d2,a3) proof: Report undersized categories only as insufficient evidence.
- counts (d2) proof: Show counts for flagged categories.
- uncertainty (d2) proof: Quantify uncertainty per flag.
- examples (d2) proof: Trace flags to concrete item IDs.
- control (a1) proof: Identical revisions produce no flags.
- hidden (a2) proof: A local synthetic decline stays visible despite aggregate improvement.
- order (a4) proof: Reordering alone has no effect.
- mismatch (a5) proof: A coverage mismatch prevents a clean comparison.

## RESEARCH-50 (20)

- budget (d1) code: Allocate the total error budget across interim looks.
- maximum (d1) proof: Enforce the maximum item count.
- undecided (d1) proof: Allow an undecided result.
- official (d1) code: Leave the official runner unchanged.
- publication (d1) code: Preserve the publication policy.
- orders (d2) proof: Replay the same complete histories in multiple seeded orders. A new history for every seed cannot isolate order effects.
- passing (d2) study: Compare clear-pass decisions to full evaluation.
- borderline (d2) study: Compare borderline decisions to full evaluation.
- failing (d2) study: Compare clear-fail decisions to full evaluation.
- consumption (d2) study: Compare item consumption across regimes.
- disagreement (d2) study: Quantify disagreement with full evaluation.
- target (d2) study: Identify the advance qualification target.
- tolerance (d2) study: Identify the advance error tolerance.
- workload (d2) study: Relate saved items to measured workload.
- error-control (a1) proof: Independently verify sequential error control by enumeration or a justified reference.
- prefix (a2) proof: Appending unseen outcomes cannot change a prior decision.
- inconclusive (a3) study: Quantify the cost of inconclusive runs.
- rates (a4) study: Report observed error rates with uncertainty. Identify how each early decision was compared with its full result and where uncertainty was quantified.
- billing (a4) study: Separate projected savings from billed costs.
- board (a5) proof: Exclude partial runs from the leaderboard.
