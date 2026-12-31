# Research review checklist

Each bullet requires one finding. The references d1, d2 and so on identify the public deliverables.
The references a1, a2 and so on identify acceptance sentences in their original order, including
those also covered by controlled examples. A scope entry is context only. The count in each
heading protects against dropped checks. The evidence types and shared rules are in
[research_review.py](../research_review.py). Continue with [tickets 26–50](research-checklist-26-50.md).

## RESEARCH-1 (14)

- edit-revision (d1) code: Successive edits have distinguishable revisions.
- recreated-note (d1,a2) proof: Recreating identical text cannot revive a deleted revision.
- ordinary-edit (a2) proof: An unconditional edit invalidates the old revision.
- conditional-success (d2) proof: A matching revision commits the requested change.
- conflict (d2) proof: A stale revision returns a distinct conflict.
- missing (d2) proof: A nonexistent note produces the missing-note outcome.
- one-winner (a1) test: Two writes racing on one revision produce exactly one winner.
- ordinary-reopen (d3) proof: Ordinary editing still works after reopening storage.
- conditional-reopen (d3) proof: Conditional edits compare against persisted revisions after restart.
- persistent-text (a3) study: Trace the accepted text across the release.
- persistent-revision (a3) study: Trace the accepted revision across the release.
- oversize-text (a3) test: Reject an oversized edit without changing text.
- oversize-revision (a3) test: The rejection leaves the revision unchanged.
- access (d3) proof: Existing note access rules admit and refuse the same callers as before.

## RESEARCH-2 (17)

- seed (d1) code: The in-process decoder reproduces a seeded draw stream.
- lookahead (d1) code: The decoder varies draft depth.
- token-limit (d1,a5) proof: No generation exceeds the token budget.
- end (d1,a5) proof: Nothing follows the end token.
- reference (d2) proof: Independently compute target probabilities for short context-dependent sequences.
- tolerance (d2) study: Identify the statistical threshold fixed before sampling.
- first-token (a1) proof: Compare first-token frequencies with the specified target.
- conditional (a2) proof: Check a next-token conditional that would expose correct marginals with a wrong continuation.
- rejection (a3) proof: Rejected suffixes are excluded from output.
- all-accepted (a4) proof: Identical distributions accept all eligible proposals.
- identical (d3) job: Compare against direct sampling on identical distributions.
- partial (d3) job: Compare against direct sampling with partial overlap.
- disjoint (d3) job: Compare against direct sampling with disjoint support.
- draft-cost (d3) result: Reconcile reported draft work to measured counts.
- acceptance (d3) result: Reconcile the accepted proposal count.
- target-cost (d3) result: Reconcile target work separately from draft work.
- regression (a6) result: Identify where speculation costs more than the direct baseline.

## RESEARCH-3 (18)

- resume (d1) code: The runner resumes a bound, interrupted evaluation.
- committed (d1) code: Evalkit recognizes a previously committed report on retry.
- report-rights (d1) proof: Reporting preserves the existing authority boundary.
- publication (d1) proof: Publication still requires its original authority.
- runner-revision (d2) study: Connect the merged runner revision to the serving Evalkit release.
- control (a1) job: A fresh uninterrupted control finishes successfully.
- interruption (a2,a4) job: The interrupted attempt stopped after binding and before natural completion.
- later-attempt (a2) job: The subsequent attempt actually completed the interrupted evaluation.
- same-job (d3,a2) job: Both attempts use the same job ID.
- same-principal (a2) job: The job principal is unchanged across attempts.
- original-run (d3) live: Connect resumed reporting to the original evaluation run.
- coverage (d3,a2) live: Every original item is covered.
- metrics (d3) study: Reconcile recovered metrics to recorded results.
- version (d3,a2) live: Recovery produces exactly one reported results version.
- lost-confirmation (a3) test: Reproduce a lost confirmation across storage reopening.
- repeat-metrics (a3) test: The replay leaves the original metrics intact.
- repeat-version (a3) test: The replay leaves the version unchanged.
- no-republish (a3) test: Repeating the report does not republish it.

## RESEARCH-4 (17)

- limit (d1) code: Identify the bound on placement search.
- complete (d1) proof: A successful placement assigns every member.
- atomic (d1) proof: An unsuccessful search preserves all existing reservations.
- cordons (d1) proof: Cordoned nodes cannot receive group assignments.
- ordinary (d1) proof: Existing single jobs consume capacity during search.
- packing (a1) proof: Fit the two-then-four CPU group in the specified fleet.
- memory (a2) proof: Memory exhaustion leaves no partial allocation.
- duplicate (a2) proof: A repeated member ID leaves no partial allocation.
- required-node (a2) proof: An unavailable required node leaves no partial allocation.
- restore (d2,a3) proof: Release returns exactly the successful group's resources.
- mixed (d2,a4) proof: Exercise overlapping ordinary and group reservations.
- demands (d3) study: Compare both placement policies on the same reproducible demands.
- search-cost (d3) study: Quantify search cost.
- rejections (d3) study: Compare rejected group counts.
- idle (d3) study: Compare unused resources.
- enumeration (d3,a4) proof: Independently enumerate feasibility for every small-fleet decision.
- accounting (d2,d3) proof: Reconcile reservations and releases against starting capacity.

## RESEARCH-5 (17)

- inspect (d1) code: The selected recurring version can be inspected.
- optional (d1) code: A schedule can omit the version.
- resolution (d1) proof: Resolve the selection at firing time.
- unavailable (d1,a4) proof: An invalid or nonexistent selection starts no execution.
- late-version (d1) proof: A later firing uses the chosen version after it becomes available.
- restart (d2,a3) proof: Reopening service state preserves the schedule choice.
- release-content (a1) release: Check the reviewed Controlplane merge in the serving Agents revision.
- classifier (d3) study: Identify the fresh classifier's behavior on synthetic summaries.
- definitions (d3) live: Identify two saved definitions for the same trial subject.
- principal (d3) live: Attribute each firing to its recorded principal.
- identity (d3) live: Link executions to the actual version used.
- pinned-before (d3,a2) live: A pinned firing completes before the edit.
- pinned-after (d3,a2) live: The post-edit pinned execution completes on the same definition.
- ordinary-before (d3,a2) live: An ordinary firing completes before the edit.
- ordinary-after (d3,a2) live: The later ordinary execution completes on the newer definition.
- cleanup (a4) live: Trial schedules have no future firings after cleanup.
- access (d1) proof: A pinned firing is still refused once its creator may no longer run the agent.

## RESEARCH-6 (20)

- item (d1) code: Persist the observed response identity per item.
- summary-coverage (d1) proof: The summary accounts for item coverage.
- models (d1) proof: The summary enumerates distinct answering models.
- providers (d1) proof: Provider totals reconcile with item records.
- identity-source (d2) code: Derive comparisons from stored item metadata.
- match (d2) proof: Recognize matching observed models.
- different (d2) proof: Recognize distinct observed models.
- mixed (d2,a4) proof: Mixed identities remain distinguishable after reopening.
- unknown (d2,a4) proof: Missing metadata stays unknown after reopening.
- legacy-score (a4) proof: Preserve historical scores on older records.
- legacy-identity (a4) proof: Older reports without metadata have unknown provenance.
- alias-pair (d3,a2) job: Completed bounded evaluations requested at least two accepted aliases.
- reports (d3,a2) live: Link each alias trial to its complete reported evaluation.
- response-model (d3) live: Link the reports to observed item response identities.
- principals (a2) job: Match the reports' principals against Jobsvc.
- cross-check (a3) job: A separate bounded probe queried the same aliases.
- agreement (a3) result: Compare observed answering models against the stored summaries per alias.
- scope-claims (a5) study: Restrict conclusions to observed responses without inferring hidden routing or future behavior.
- serving (a1) release: Evalkit serves the merged identity changes.
- private (d1) proof: Exclude prompts, answers and credentials from the new metadata.

## RESEARCH-7 (15)

- determinism (d1) proof: Reusable preparation returns deterministic partitions.
- membership (d1) code: Trace examples to their assigned families.
- duplicates (d2) study: Verify independently labeled duplicates.
- rewrites (d2) study: Verify independently labeled equivalent rewrites.
- shared-answers (d2) study: Verify unrelated labels despite shared answers.
- overlap (d3) study: Compare remaining overlaps under record and family splits.
- categories (d3) study: Compare category coverage under both splitting policies.
- permutation (a1) job: Exercise the merged component on reordered copies of the labeled corpus.
- sharding (a1) job: Vary shard arrangements on the same corpus.
- family-integrity (a2) proof: No known family crosses a split.
- false-merge (a2) proof: Equal answers alone do not merge unrelated examples.
- conservation (a2) proof: Account for every original record.
- overlap-check (a3) proof: Independently recompute overlap.
- coverage-check (a3) proof: Independently recompute category coverage.
- limits (a4) study: Restrict equivalence conclusions to labeled cases.

## RESEARCH-8 (18)

- operations (d1) study: Independently check all 50 operation labels.
- steps (d1) study: Independently check all 50 reasoning step estimates.
- tokens (d1) study: Independently check token lengths for all 50 items.
- disputes (d1) study: Preserve disputed labels visibly.
- builder (d2) code: Reusable builder enforces equal item counts.
- constraints (d2) study: Identify coverage requirements fixed before selection.
- objective (d2) code: Verify the objective balances length against reasoning load.
- sensitivity (d2) study: Recompute the effect of disputed labels.
- first-form (d3,a2) study: Check ten source IDs in the first form against coverage constraints.
- second-form (d3,a2) study: Check ten source IDs in the second form against coverage constraints.
- inventory (d3,a1) study: Reconcile the disjoint forms and explicit exclusions to all 50 IDs.
- random (d3) study: Compare the balance against seeded random draws.
- original-items (d3) proof: Original item definitions remain intact.
- original-scores (d3) proof: Original scores remain intact.
- optimality (a3) proof: Enumerate small pools independently to establish best balance.
- counterexample (a3) proof: Show equal lengths masking a missing operation.
- infeasible (a4) proof: Report infeasibility for one required item across two forms.
- limits (a5) study: Avoid inferring equal empirical difficulty from balance.

## RESEARCH-9 (15)

- cache (d1) code: The merged loader reuses eligible local shards.
- staleness (d1) code: Stale shards cannot be used unchecked.
- transfer (d2,a2) result: Compare actual transferred shard bytes for unchanged cached and uncached loads.
- reuse (d2) result: Report observed reuse in both conditions.
- latency (d2) result: Compare loading times under matched conditions. For met add timings containing cached and uncached objects, each with seq (a cited successful job record) and quote (a separate verbatim numeric duration including its time label or unit from that job's stdout or stderr). Bytes and total job time cannot substitute for loader time.
- reproduction (d3) study: Identify reproducible cache setup and load order.
- current (a1) live: Use a current authorized model manifest.
- merged (a1) job: Bounded jobs exercise the merged loading option.
- same-model (a2) study: Both loads produce the same verified model.
- inventory (a2) study: Both loads produce the same verified shard inventory.
- damage (d3,a3) proof: Damaged bytes cannot yield an accepted invalid load.
- incomplete (a3) proof: Partial copies cannot yield an accepted invalid load.
- manifest-change (d3,a3) proof: A manifest change invalidates affected local content.
- byte-accounting (a4) study: Separate declared size from measured traffic.
- limits (a4) study: Avoid extrapolating to production-scale speedups.

## RESEARCH-10 (25)

- budget (d1,a1) study: Identify a bounded sampling plan fixed before viewing results.
- reusable (d1) code: Repeated sampling respects its declared budget.
- initial (d1) code: Identify the initial answer independently of subsequent votes.
- agreement (d2,a3) proof: Independently recompute agreement per item.
- accuracy (d2,a3) proof: Recompute correctness of initial answers from the original records.
- missing (d2) proof: Count missing responses separately.
- unusable (d2) proof: Account for unusable responses.
- items (a2) study: Reconcile the selected item inventory.
- attempts (d2,a2) study: Reconcile attempted samples to raw records.
- brier (d3,a3) proof: Independently reproduce Brier loss comparisons.
- errors (d3) study: Compare error rates across coverage levels.
- coverage (d3,a3) proof: Independently reproduce coverage calculations.
- calls (d3) study: Verify the number of inference calls.
- charges (d3) result: Reconcile cluster charges.
- benefit (d4) study: Assess whether agreement helps prioritize review.
- size (d4) study: Explain uncertainty from sample size.
- diversity (d4) study: Explain limits due to response diversity.
- arithmetic (a1) job: Exercise the merged component on existing arithmetic items.
- knowledge (a1) job: Exercise it on existing general-knowledge items.
- wrong (a4) test: Exercise unanimous incorrect responses.
- disagreement (a4) test: Exercise disagreement around a correct response.
- tie (a4) test: Exercise ties.
- missing-case (a4) test: Exercise missing responses.
- constant (a5) proof: The constant-confidence baseline uses exactly the same initial answers.
- identity (a6) study: Distinguish requested names from verified backend evidence.
- scope: A finding of no predictive benefit is acceptable.

## RESEARCH-11 (23)

- durable (d1) code: Persist each decision by schedule and due time.
- failure-reason (d1) proof: Record a reason for every considered nonexecution.
- reopen (d2,a6) test: Preserve history across storage reopening.
- stopped (d2) proof: Stopping an execution preserves the occurrence record.
- resume (d2) proof: Resuming does not duplicate history.
- release-content (d4,a1) release: Verify the reviewed Controlplane merge in serving Agents.
- registration (a2) live: Identify a fresh research check by its registration identity.
- version (a2) live: Trace its saved version.
- history (a3) live: Distinguish schedule occurrence history from execution history.
- ordinary (d4,a4) live: Demonstrate an ordinary successful firing in the bounded study.
- overlap (a4) live: Identify an observed due time while the previous execution remains stopped.
- recovery (a4) live: Show a later success after that execution finishes.
- considered (d3,a5) study: Explain every considered occurrence.
- unique-link (a5) proof: Each success maps to its correct execution exactly once.
- failed (a6) test: Exercise a failed firing.
- race (a6) test: Exercise competing lifecycle changes.
- deletion (d2,a7) proof: Deletion preserves prior history.
- no-future (a7) proof: Deletion blocks subsequent firings.
- reconciliation (d3,a8) proof: Independently reproduce the occurrence coverage figures.
- unknown (d3,a8) study: Unobserved intervals are explicitly unknown.
- schedules (a9) live: Trial schedules have no remaining firings.
- executions (a9) live: No trial execution remains unfinished.
- authority (d1) proof: Existing permission checks still refuse unauthorized schedule changes and firings.

## RESEARCH-12 (25)

- timelines (d1) study: Trace bounded timelines from creation through observation end.
- quality (d1) study: Distinguish evidence quality from run status.
- observations (d2) proof: Reproduce information available at each scheduled check.
- stop-cost (d2) proof: Stop charging reads at discovery per run.
- delay (d2) proof: Compute discovery delay per report.
- unresolved (d2) proof: Keep unresolved runs visible.
- times (d3) proof: Independently reconstruct discovery times.
- reads (d3) proof: Independently reconstruct read counts.
- budgets (d3) study: Compare exact calendars on one grid for multiple budgets.
- reported (a1) live: Identify a fresh reported run.
- pending (a1) live: Identify a fresh run unreported at the horizon.
- job-link (a2) study: Reconcile timelines with job records wherever jobs exist.
- objective (d3,a3) proof: Minimize total discovery delay for in-horizon reports on complete histories.
- common (a3) proof: Use one common calendar within each budget.
- final (a3) proof: Include the mandatory final check in the budget.
- enumeration (a4) proof: Enumerate small calendars independently to reproduce the optimum.
- simultaneous (a4) proof: Exercise simultaneous reports.
- boundary (a4) proof: Exercise boundary reports.
- ties (a4) proof: Exercise tied optima.
- scale (a5) study: Show at least 60 candidate times with eight checks allowed.
- large-optimum (a5) proof: Independently establish the larger case's optimum.
- holdout (d4,a6) study: Compare evenly spaced checks on histories excluded from selection.
- incomplete (d4,a7) study: Show sensitivity to explicitly marked incomplete evidence.
- failed-reads (d4) study: Show sensitivity to failed reads.
- no-false-discovery (a7) proof: Unsuccessful reads never establish completion.
- scope: No improvement over the baseline is an acceptable finding.

## RESEARCH-13 (28)

- private (d1) code: Replies stay within the original participant pair.
- thread (d1,d2) proof: Conversation and search identify the correct root.
- content (d2) proof: Both views return current text.
- authorship (d2) proof: Both views identify the author.
- indicators (d2) proof: Both views retain edit status.
- uniqueness (d2) proof: Neither view duplicates messages.
- per-reader (d3) proof: Unread state belongs to each participant.
- service (a1) release: Verify thread support in the serving Chat revision.
- authorized (a1) live: Show a controlled conversation between distinct authorized participants.
- roots (a2) live: Show multiple thread roots in one conversation.
- separation (d4,a2) live: Show a separate conversation sharing a participant.
- conversation (a3) proof: Both participants recover the correct replies in conversation.
- search (a3) proof: Both recover the correct replies through search.
- privacy (a4) proof: A nonparticipant cannot read replies.
- independence (d3,a5) proof: Reading one thread leaves another's unread replies intact.
- self (d3,a6) proof: Self-authored replies are excluded from unread counts.
- identity (d4,a7) proof: An author edit retains message ID.
- membership (a7) proof: Editing retains thread identity.
- obsolete (a7) proof: Obsolete search text is replaced.
- edited (a7) proof: Edits preserve visible edit indicators.
- unauthorized (a8) proof: Refuse non-author edits.
- target (a8) proof: Refuse invalid reply targets.
- reopened-links (d4,a9) proof: Relationships survive restart.
- read-state (d4,a9) proof: Participant read state survives restart.
- later-edit (a9) proof: A reply edited after reopening stays associated.
- legacy (d4,a10) test: Existing direct messages remain compatible.
- channels (d4,a10) test: Preserve channel rules in controlled fixtures.
- channel-scope (a10) study: Label fixture-only channel evidence accurately.

## RESEARCH-14 (22)

- identity (d1) code: Identify each experiment in the study representation.
- sharing (d1,a1) proof: Show compatible shared preparation in the common portfolio.
- dependencies (d1) code: Track dependencies.
- conflicts (d1,a1) proof: Demonstrate mutually exclusive alternatives in the common portfolio.
- mandatory (d1,a1) proof: Demonstrate mandatory work in that portfolio.
- cost-source (d1,a1) study: Trace costs to sources with explicit units.
- value-source (d1,a1) study: Trace additive scientific values to their source.
- frontier (d2) code: Compute exact achievable value by budget.
- selection (d2,d3) proof: Reconstruct a feasible selection for every improvement.
- cost (d2,d3) proof: Independently reconstruct each improvement's cost breakdown.
- enumeration (d3,a2) proof: Independently enumerate all improvements on small instances.
- infeasible (a2) proof: Distinguish infeasible budgets from feasible zero value.
- ties (a2) proof: Verify selected experiments attain the optimum when alternatives tie.
- scale (a3) study: Identify the structured case with at least 24 optional experiments.
- reported-points (a3) study: Identify the full set or count of reported improvements for that large case.
- independent-points (a3) proof: Identify exactly which budgets the independent optimality check covers for the same large case. Recomputing cost or value proves feasibility only.
- frontier-coverage (a3) study: Establish independent optimality for every reported improvement of the large case. For met include coverage with reported (total improvement points), verified (how many of those points have an independent optimality check) and source_check (verbatim excerpt of the check in cited tests or code). The counts must match. Small cases and sampled budgets cannot prove the rest.
- preparation (d3,a4) result: Reconcile completed preparation charges to bounded Jobsvc measurements.
- experiment (a4) result: Reconcile completed experiment charges to Jobsvc.
- one-charge (a4) proof: Count compatible shared preparation once.
- sensitivity (d3,a5) study: A prospective cost perturbation changes the preferred selection.
- history (a5) proof: Preserve historical charges under perturbation.
- scope: No automatic dispatch of proposed portfolios is required.

## RESEARCH-15 (24)

- solutions (d1) study: Identify the bounded collection of worked solutions.
- sources (d1) proof: Link solutions to identifiable source questions.
- definitions (d1) code: Version category definitions.
- categories (a1) study: Cover all five observed arithmetic categories.
- variants (a1) study: Show multiple solution variants.
- overlap (d1,a1) study: Trace overlapping ratings to at least three distinct reviewer identities in the study data.
- eligible (d2,a2) proof: Independently reproduce eligible comparison counts with missing ratings.
- observed (d2,a2) proof: Independently reproduce observed agreement.
- adjusted (d2,a2) proof: Independently reproduce the documented nominal chance correction.
- disagreement (d2) study: Show disagreement by category.
- coverage (d2) study: Quantify coverage.
- missing (d3) study: Assess sensitivity to missing judgments.
- definitions-change (d3) study: Measure sensitivity to changed category definitions.
- grouping (d3,a4) study: Compare uncertainty under source grouping versus independent variants.
- unanimous (d4,a3) test: Verify a unanimous reference case.
- systematic (d4,a3) test: Verify systematic disagreement.
- undefined (d4,a3) test: Distinguish undefined chance correction.
- abstain (d4,a3) test: Exercise abstention.
- absent (d4,a3) test: Exercise absent coverage.
- incompatible (a5) proof: Incompatible revisions cannot silently enter the analysis.
- retention (d4) live: Trace the retained study snapshot to the service record.
- replay (a6) proof: Reproduce original results from the snapshot after a note changes.
- refresh (a6) proof: Fresh analysis identifies the changed material.
- conclusions (d4) study: Limit conclusions to the supplied ratings.
- scope: A finding of poor agreement is acceptable.

## RESEARCH-16 (25)

- catalog (d1,a1) study: Identify two current catalog checkpoints by their different shard inventories.
- placement (d1) code: Trace individual replica placements.
- storage (d1) code: Account for storage cost.
- hypothetical (d1) study: Separate catalog observations from hypothetical layouts.
- overlap (d1,a4) proof: Represent overlapping hazard domains.
- individual (d2) proof: Compute exact individual availability.
- joint (d2) proof: Compute exact joint availability.
- survivors (d2) proof: Recover surviving replica inventories.
- minimal (d2) proof: Identify inclusion-minimal hazards preventing recovery.
- inventories (d3,a2) proof: Verify identical replica inventories across hypothetical layouts.
- equal-cost (d3,a2) proof: Verify equal storage cost.
- exposure (d3,a2) study: Explain the different shared-hazard exposure under the stated storage assumptions.
- correlation (d4) proof: Exercise correlated failures.
- shared (d4) proof: Exercise a dependency shared between checkpoints.
- reference (d4,a3) proof: Enumerate every surviving checkpoint combination directly from placements.
- probability (a3) proof: Independently verify the probability of each combination.
- cuts (a3) proof: Independently enumerate every minimal failure set per checkpoint.
- certain (a4) proof: Exercise probability-one events.
- impossible (a4) proof: Exercise probability-zero events.
- redundancy (d4,a4) proof: Show complete recovery despite reduced redundancy.
- scale (a5) proof: Identify a structured case with at least 30 independent elementary hazards.
- large-result (a5) proof: Independently verify exact probabilities for that case.
- preference (d3,a6) study: Show a preference reversal or establish invariance over the tested range.
- mass (a7) proof: Reconcile total probability mass.
- sizes (a7) study: Distinguish declared sizes from measured file sizes.
- scope: No real outage, package alteration or inference experiment is required.

## RESEARCH-17 (20)

- schema (d1) code: Version the summary schema.
- partition (d1) code: Identify the originating partition.
- scoring (d1) code: Define the scoring convention.
- bins (d1) code: Define confidence-bin boundaries.
- correctness (d1) proof: Record bin-level correctness.
- loss (d1) proof: Retain the statistics needed for pooled loss.
- order (d2,a2) proof: Out-of-order delivery preserves the merged result.
- redelivery (d2,a2) proof: Repeating a partition has no effect.
- collision (d2,a3) proof: Reject conflicting repeats.
- bin-mismatch (d2,a3) proof: Reject mismatched bins.
- compatibility (d2) proof: Reject incompatible summary conventions.
- missing (d2,a5) proof: Missing work prevents a complete report.
- experiment (d3) job: Exercise multiple partitions of controlled predictions on seeded arithmetic IDs.
- calibration (d3,a1) proof: Independently recover zero pooled calibration error in the specified two-partition case.
- brier (d3,a1) proof: Independently recover pooled Brier loss 0.25.
- pooled (d3) proof: Independently reproduce the experimental pooled statistics.
- size (d3) study: Compare summary size to per-item records.
- empty (a4) test: Exercise empty bins.
- boundary (a4) test: Exercise exact bin boundaries.
- one (a4) test: Exercise confidence one.

## RESEARCH-18 (17)

- inspect (d1) code: Expose an inspectable limit per registration.
- authority (d1) proof: Preserve existing IAM checks on limits.
- versions (d1,a5) proof: Changing a definition version cannot reset capacity.
- sources (d1,a5) proof: A scheduled arrival competes with a direct execution.
- fifo (d2) proof: Preserve order among eligible requests for one registration.
- queue (a1) proof: A second execution waits at limit one.
- other (d2,a1) proof: Dispatch an unrelated eligible registration to a free runner.
- serve (d3) release: Trace enforcement to the reviewed serving Agents release.
- fresh (d3) live: Identify the new registration used in the trial.
- starts (d3) test: Independently observe actual starts.
- stop (d3,a2) test: Observe slot release on stop.
- resume (d3,a2) test: Resumption must reacquire capacity.
- cancel (d3,a4) test: Cancellation consumes no slot.
- lower (a3) proof: Lowering the limit does not terminate active work.
- ledger (d3) study: Reconcile observed intervals with a capacity ledger over limit changes.
- restart (d1,d3,a5) test: Verify the same limit after a service restart.
- uncapped (d2) proof: An agent without a limit still runs several executions at once.

## RESEARCH-19 (25)

- alignment (d1) code: Make alignment optional per normalized document.
- revision (d1) code: Bind the record to the source revision.
- vocabulary (d1) code: Bind the record to the vocabulary.
- tokens (d1) proof: Preserve ordinary token IDs.
- text (d1) proof: Preserve original document text.
- forward (d2) proof: Map source ranges to tokens.
- reverse (d2) proof: Map tokens back to source ranges.
- partial (d2) proof: Define partial-word boundaries.
- empty (d2) proof: Define empty-span behavior.
- repeated (a1) proof: Distinguish equal text at different positions.
- whitespace (a2) proof: Preserve the labeled occurrence through leading whitespace.
- truncation (a2) proof: Truncation cannot silently relocate a label.
- accented (d2,a3) proof: Recover valid source ranges for byte fragments of accented characters.
- emoji (d2,a3) proof: Recover valid source ranges for byte fragments of emoji.
- roundtrip (a4) proof: Exact spans round-trip.
- expansion (a5) proof: Explicitly mark expanded ranges.
- discarded (d2,a5) proof: Explicitly mark discarded ranges.
- stale-input (a6) proof: Reject stale records after input changes.
- stale-vocabulary (a6) proof: Reject stale records after vocabulary changes.
- seeded (d3) study: Identify the seeded general-knowledge prompts studied.
- multilingual (d3) study: Identify controlled multilingual examples.
- storage (d3) study: Quantify alignment storage overhead.
- extra-text (d3) study: Quantify extra text enclosed by token boundaries.
- originals (d3) proof: Verify that expected source excerpts were captured before alignment.
- vocabulary-comparison (d3) study: Compare two actual vocabulary outcomes on those same excerpts.

## RESEARCH-20 (27)

- chain (d1) code: Represent edition links with distinct evaluation IDs.
- curator (d1) proof: Persist the curator for each link.
- timestamp (d1) proof: Persist the correction time.
- reason (d1) proof: Persist the correction rationale.
- differences (d1) proof: Persist item differences.
- authority (d1,a4) proof: Existing curation authority rejects read-only writers.
- http (d1) proof: Expose inspection over HTTP.
- tools (d1) proof: Expose inspection through tools.
- closure (d2) proof: Close the predecessor to new runs.
- admission (d2) proof: Accept new runs on its successor.
- items (d2) proof: Original runs retain their items.
- metrics (d2) proof: Original runs retain their metrics.
- publication (d2) proof: Preserve prior publication history.
- race (d2,a1) test: Exactly one concurrent successor wins on disposable data.
- restart (d2) test: Chain state survives reopening.
- duplicate (a2) proof: A duplicate ID leaves the predecessor open and unchanged.
- invalid (a2) proof: An invalid definition leaves the predecessor open and unchanged.
- serving (d3) release: Identify the serving deployment of the reviewed Evalkit code.
- copy (d3) live: Register an isolated copy of seeded arithmetic.
- first-replacement (d3) live: Show the first live replacement.
- second-replacement (d3) live: Show a second replacement of that successor.
- inventory (d3) study: Record the deployment with all three linked IDs.
- intact (d3) study: Verify original evaluations remain unmodified.
- latest (a3) proof: Resolve the latest edition after two replacements.
- references (a3) proof: Recover each run's original reference along the chain.
- completion (a5) proof: An earlier run finishes against its original definition.
- board (d2,a5) test: The earlier run never appears on the successor's board.

## RESEARCH-21 (22)

- primitives (d1) code: Use the existing retry primitives in the local simulation.
- clock (d1) code: Reproduce timing with a controlled clock.
- clients (d1) proof: Simulate simultaneous clients.
- capacity (d1) proof: Enforce finite dependency capacity.
- isolation (d1) code: Keep the simulated failures isolated from running services.
- demand (d2) study: Verify identical demand across fixed delays, jitter and breaker policies.
- healthy (d2) study: Show the healthy control.
- outage (d2) study: Compare sustained failure.
- recovery (d2) study: Compare intermittent recovery.
- holdout (d2) study: Evaluate a burst trace withheld from tuning.
- timestamps (d2) proof: Independently reconcile counts to event timestamps.
- attempts (d3) result: Recompute attempts per original request in bounded replays.
- peak (d3) result: Identify peak simultaneous attempts.
- timely (d3) result: Count timely completions.
- unnecessary (d3) result: Count unnecessary refusals.
- delay (d3) result: Measure recovery delay.
- thirty (a1) proof: Recover 30 attempts under the specified unbroken retry budget.
- open (a2) proof: An open shared breaker admits no ordinary attempts.
- probe (d1,a2) proof: Enforce one concurrent recovery probe at most.
- expiry (a3) proof: Expired calls start no further attempts.
- final (a4) proof: Each original request has exactly one final outcome.
- tradeoff (a5) study: Show fewer attempts costing useful completions.

## RESEARCH-22 (18)

- add (d1) code: Add directed links within a project.
- remove (d1) code: Remove directed links.
- boundary (d1) proof: Prevent cross-project dependencies.
- parents (d1) proof: Keep parent structure independent of links.
- types (d1) proof: Do not change task types when links change.
- assignments (d1) proof: Preserve assignments when links change.
- outstanding (d2) proof: Expose unfinished prerequisites.
- impact (d2) proof: Identify open work freed by a proposed closure.
- explanation (d2) proof: Provide a path from a blocked ticket to unfinished work.
- http (d2) test: Exercise the two-review dependency through HTTP.
- tools (d2) test: Exercise it through the agent tools.
- diamond (a1) proof: Closing the common prerequisite frees both reviews.
- delivery (a1) proof: Delivery waits for both reviews.
- reopening (a2) proof: Reopening a review blocks delivery again.
- cycle (a3) proof: Refuse cycles without mutation.
- self (a3) proof: Refuse self-links without mutation.
- restart (a4) proof: Preserve links on restart.
- queue (a4) proof: Preserve the numbered main queue.

## RESEARCH-23 (21)

- opt-in (d1) code: Snapshot use is optional.
- shared (d1) proof: Every stage of a trial uses its common snapshot.
- revision (d1) code: Identify the snapshot revision.
- provenance (d1) proof: Trace each effective setting to its source layer.
- cross-stage (d2) proof: Validate interacting settings across stages.
- compatibility (d2) proof: Preserve the existing loader behavior for other callers.
- benchmark (d3) proof: Exercise the in-process throughput benchmark.
- overlap (d3) proof: Show the second trial starting before the first finishes.
- synthetic (d3) proof: Use only synthetic configuration and environment values.
- first-revision (a1) proof: The in-flight trial finishes entirely on its original revision.
- later-revision (a1) proof: The later trial observes a successful inter-stage reload.
- workload (d3) proof: Independently predict and check workload sizes during reload.
- outputs (d3) proof: Independently predict and check benchmark outputs during reload.
- masked (a2) proof: A masked YAML edit leaves the override effective.
- removal (d2,a3) proof: Removing the override exposes the latest valid lower layer.
- invalid (d2,a4) proof: A failed reload exposes no partial change.
- changed-files (a5) proof: Show source files changed before replay.
- first-workload (a5) proof: Replay the first retained snapshot to reproduce its workload.
- first-output (a5) proof: Match the first replay's actual results against the original results.
- second-workload (a5) proof: Replay the second retained snapshot to reproduce its workload.
- second-output (a5) proof: Match the second replay's actual results against the original results.

## RESEARCH-24 (14)

- transitions (d1) code: Persist transition history per execution.
- runner (d1) code: Persist runner assignments.
- visible (d1) proof: Expose recorded history with each execution.
- version (d1) proof: Preserve the executed version after a definition change.
- queued (d2,a1) proof: Check 3 total queued seconds on the controlled timeline.
- running (d2,a1) proof: Check 8 total active seconds on that timeline.
- stopped (d2,a1) proof: Check 11 stopped seconds on that timeline.
- open (d2) proof: Mark intervals lacking an end.
- reconcile (d2) study: Reconcile available spans to sampled executions by observable ID.
- gaps (d2) study: Explain gaps in the isolated trial.
- resume (a2) proof: Resume keeps the same execution ID.
- cancel (a3) proof: A cancelled queued execution accrues no active time.
- missing-interval (a4) proof: Missing spans leave recorded intervals intact.
- missing-runner (a4) proof: Missing spans cannot invent assignments.

## RESEARCH-25 (18)

- roots (d1,a1) test: Collect across more than 50 thread starts.
- replies (d1,a1) test: Collect more than 50 replies on one thread.
- old-thread (d1) proof: Include an in-range reply to an older thread.
- group (d1) proof: Group entries by thread.
- links (d1) proof: Link each entry to its source.
- privacy (d1,a4) test: Include a private fixture message and verify its exclusion.
- boundary (d2) code: Persist completion separately for each channel.
- destination (d2) code: Changing only the destination cannot reuse another destination's completion boundary.
- page-interruption (a2) test: Identify the interruption exercised during paginated collection.
- page-retry (a2) test: Recover the digest after that page interruption.
- write-failure (d2,a2) test: Identify a Notes write that actually fails in the disposable fixture. A lower boundary commit is not a write failure.
- no-advance (d2,a2) test: Verify the failed write leaves the last successful completion boundary intact.
- write-retry (d2,a2) test: Demonstrate a successful retry of the same interval after the write failure.
- edits (d2) study: Explain edit visibility during collection.
- inventory (d2) proof: Independently reconcile recovered IDs to the test channel.
- unique (a3) proof: Include every in-range message exactly once.
- late (a3) proof: Messages beyond the boundary enter the next digest.
- unread (a3) proof: Preserve ordinary unread state.
