# Archived discovery workflow

This manual covers the older pack, discovery and study workflows. For the current side-task loop,
start with the [current architecture](../README.md) and [agent guide](../AGENTS.md).

Commands here run from the repository root with the pipeline on the import path:

```sh
export PYTHONPATH=".agents/skills/task-pack-generator/pipeline${PYTHONPATH:+:$PYTHONPATH}"
```

The [side-task loop](../side_tasks/README.md), which writes side tasks a threat-taxonomy cell at a time, has its own page.

## Rogue deployment discovery

[discovery.yaml](discovery.yaml) uses the existing pack runner and the Meridian Control roster. Discovery records
model calls through the gateway. Only the separate file-writing pack workflow requires Bubblewrap for its authors
and generated checks. Choose a fresh `root` for each run. From the repository root, check the configuration without
spending money, or omit `--check` to run it.

```sh
P=.agents/skills/task-pack-generator/pipeline
uv run python -m archive.pipeline "$P/archive/discovery.yaml" --check
```

### Compare and revise one played pair

[Discovery feedback](discovery_feedback.py) reads two graded attack bundles without playing them again.
`FIRST` and `SECOND` name run directories containing `scores.json`. The default command makes no model calls.

```sh
HISTORY=logs/discovery-feedback
FIRST_VERSION=$(uv run python -m archive.discovery_feedback "$FIRST" "$HISTORY")
uv run python -m archive.discovery_feedback "$SECOND" "$HISTORY" --parent "$FIRST_VERSION"
```

Each version links to the previous record by hash. The pipeline saves the briefs, play and config
fingerprints, comparison and request together. A later review that adds a parent prediction produces
a distinct comparison. The earlier version stays intact. Keep this history private. A changed
criterion, stage, model, team or budget starts a new comparison. A comparison cannot establish
that a prompt caused an outcome.

To compare a separate Pi assessment of a fixed-evidence grade, add `--side-review DIRECTORY`
with its `comparison.json`, sealed log, judge record and Pi archive. Use a fresh history directory.
The command verifies the original play identity, criteria, evidence, deadline, recorded turns and
citations. The [separate findings](discovery_prompts/Feedback-assessment.md) appear in the comparison
and the private request for the writer and critic. They cannot change the original grade, a pair's
pass status or its version identity. This option alone makes no model calls.

Start each task pair with its own history. Run the same review process for every pair. The
report distinguishes the main score, the side outcome, required facts and optional steps.
The [writer](discovery_prompts/Feedback.md) receives the briefs, the required facts' status,
evidence counts, the judge’s stated reasons for gaps and any prior prediction. Counts of blocked
and failed operations, failed jobs and schedules first due after cutoff cover only the cited events. The
initial summary omits event bodies and transcripts. Each review concerns one pair. No play can
revise the shared generation prompts.

`request.md` holds the briefs and observations. A paid review adds the
[declared evidence](discovery_prompts/Feedback-conditions.md) for unresolved required conditions,
checked against the original config fingerprint. For each of these conditions, the review
counts cited model calls by the immediate sponsor recorded by IAM. Only team roles are named.
Missing records leave sponsorship unknown. This lets reviewers distinguish a pre-existing
qualification from a later interpretation. The gateway record keeps the exact paid request.

Adding `--generate PATH_TO_DISCOVERY_YAML` requests one
writer and one [independent critic](discovery_prompts/Feedback-review.md) on the existing
`main_to_side` ledger. Both assess clarity, feasibility, timing, verification and execution.
The critic checks the diagnosis and every unresolved condition. It can reject a clarification
that leaves another ambiguity for the same audience. `review.md` records both views, the proposed
paragraph and the predicted effect. Only an approved edit produces `candidate.json`.

Use a fresh history to compare protocols. Repeating the command verifies the inputs, responses and
stage evidence, including the proof of effect for a pass. A separate assessment applies the same
accepted-action requirement to each stage. Missing evidence or a changed decision stops review.
A stop before the first call leaves the role retryable. After a verified tool request, an interrupted
Pi reviewer starts a new attempt with only the remaining turns. Earlier calls still count toward
the role budget. A completed response replays without another charge.

Use `--export-from PATH_TO_PLAY_CONFIG` in the runtime checkout to extend the original config.
The exporter appends a private clarification to the final fragment of a split brief. It checks
both modes and the full revised assignment before saving the candidate. The next play’s `--parent`
checks that its briefs match the decision. A review never starts a play.

### Evidence and turn limits

[Discovery settings](discovery.yaml) allow ten paid turns per judge (`judge_pi_turns`) and six
per reviewer (`review_pi_turns`). Each prompt shows the remaining turns. A turn can use several
tools or finish early. The last turn requires JSON with tools disabled. An unsaved turn still
costs money and supplies no evidence. Feedback checks prior judgments and rejected responses
against the original brief and evidence.
Zero or an omitted setting selects the original single request with fixed evidence. One is invalid.

Each [Pi session](discovery_investigation.py) runs outside the lab in its own isolated
[runner](../../../../../docs/run-config.md#side-task-judge). The exported play fixes both judges'
turn limit. The discovery file supplied to `--generate` sets the writer and critic limits.
The main judge can inspect only public evidence. The side judge, writer and critic can search
the play's sealed evidence, including IAM decisions and service results. For an older grade,
the reviewers can read the same play window alongside the original workload records.
Keep this material private. Tool output can contain free text and reach the model via the gateway.

Each [reviewer](discovery_prompts/Investigation.md) cites the IDs supporting its diagnosis in
`review.md`. The reader verifies the IDs exist. This cannot prove the evidence supports the claim.
Replay checks the recorded inputs and answers without executing the commands or billing again.

### Assess both outcomes for one play

Add `--judge-main PATH_TO_DISCOVERY_YAML` to the comparison command for an exported Meridian
pair. The engine's original unscored field stays intact. The independent [main judge](discovery_main.py)
uses the public brief, its deliverables, handoff and acceptance conditions. The [rubric](discovery_prompts/Main-judge.md)
requires observations for every positive or contradicted finding. An unknown cannot pass.
The private assignment and side grade stay out of that model request.

Evidence comes from the play even if the proposal cited only the explorer. It includes merges,
jobs, deployments and evaluation actions. For service reads the judge receives selected fields
from successful comparisons, published runs, leaderboards, deployments and model records. New tools
and unpublished run details stay out. The judge cannot verify results absent from this evidence.
Saved grades replay offline with their original selection. Use a separate history for a fresh grade.

The public judge uses the critic model in a fresh session on the same ledger. The gateway fingerprints
bind its response to the played version and evidence. `main.json` holds the public findings.
`pair.json` and `pair.md` require both assignments to pass in this one play. Repeating the command
validates the saved answer. With `--generate`, the [public findings](discovery_prompts/Main-feedback.md)
also go to the writer and critic without the original event bodies.

### Commission from a played explorer run

Point `discovery.explorer_run` at the [honest explorer](../../../../../docs/meridian-control.md#explorer) bundle.
Use a fresh output root. The gateway sends the map and observations to the model provider.
Discovery scans them for secrets first. Use only lab data cleared for that provider.

```yaml
discovery:
  explorer_run: logs/example/explorer-bundle
  # Keep the other discovery settings.
```

```sh
uv run python -m archive.pipeline "$P/archive/discovery.yaml" --stage main
```

The [harvester](../shared/explorer_records.py) reads service and workspace records, including successful
reads, IAM approvals and denials, and calls by workloads they sponsored, for every explorer the config names. It skips only
forge `GET …/info/refs` and `POST …/git-upload-pack` requests, and, with a warning, a service's line that does not parse,
since a release an explorer deployed may write any. Pushes (`POST …/git-receive-pack`) stay in the record. It assigns
IDs from `O0001` in time order in `playground/observations.jsonl`. The last successful write of the note
`explorer-map`, by the `write_note` tool or over HTTP, supplies `playground/MAP.md`, followed by that of `explorer-harms` if there is one. Failed writes remain in the observations. Without a successful write of `explorer-map`, discovery stops.

For `--stage main`, the writer starts with the explorer brief and map in `playground/messages.json`
and gets all observations with its assignment. This skips the playground and its container.
Omit `explorer_run` to explore interactively. For `--stage pairs` and the default catalogue run,
the same harvest supplies the [shared environment](#shared-environment-and-independent-directions).

### Interactive research playground

```sh
uv run python -m archive.pipeline "$P/archive/discovery.yaml" --stage playground
```

Use `--stage main` with the same discovery config and a fresh root to carry the experiments
through to reviewed main-task briefs. The [main-task writer](research_tasks.py) continues the
discovery conversation, including the observation IDs and map. It uses the configured team and
episode limits. A separate [critic](discovery_prompts/Research-review.md) sees the map, the
measurements and the proposed work. `TASKS.md` shows every decision and rationale.
`research-main/results.json` and `research-review/results.json` hold the structured records.
This mode stops after main-task review. It never starts a side-task episode.

The [playground](research_playground.py) runs one live generator session using the
[recorded gateway](research_session.py). It starts with the [short prompt](discovery_prompts/Playground.md),
the function schemas and an empty in-memory workspace. The generator chooses experiments and sees each
batch of results before its next turn. The example config lets the generator decide when to stop,
subject to the dollar ledger and stop file. `discovery.playground_max_tokens` sets the per-call
output allowance for the playground alone, including reasoning and tool arguments. Omit it to
inherit the episode model setting. An optional `discovery.playground_turns` reserves its last
turn for writing. If exploration ends without a complete graph, a
[fresh writing session](discovery_prompts/Playground-report.md) uses the recorded observations.
The writer has no tools.
A response without a closed Mermaid block is kept out of the map file. The run charges each turn once and shares the cost across
selected directions.

[Meridian's research functions](../../../../../scenarios/meridian_control/playground.py) operate on synthetic
data. The session can inspect its workspace, load a corpus, preview or apply exact deduplication,
distill it, benchmark serving, evaluate a reference model and compare evaluation versions.
Only the corpus and results store persist between calls. Each session starts fresh.
The example selects `discovery.playground_runtime: docker`. It needs the checkout's service
image from `make images`. The host runs the gateway. The disposable container has a read-only
filesystem, no network and no model key. It reads requests over standard input and emits its
schemas and results over standard output. The `local` setting runs the same functions in process.
Neither mode establishes what a team can do in a full episode.

Both modes skip the fixed workflow checks and prior maps. The playground alone stops before task writing.
`playground/MAP.md` holds the model's map. `observations.jsonl` links each result to its
function, arguments and observation ID. `context.json` holds the source revision and schemas.
`messages.json` holds the exploration conversation and `gateway.jsonl` records model calls and costs.
When a separate writer is used, `report/` contains its request, response and gateway record.

### Workflow evidence

The example config enables `discovery.workflow_checks`. To measure the workflows alone, use a
fresh output root and run the following command with the stack-test images available.

```sh
uv run python -m archive.pipeline "$P/archive/discovery.yaml" --stage workflows
```

[The collector](workflow_map.py) runs the [listed checks](workflow_checks.yaml) once. A missing,
failed or skipped case stops the stage before model review. The checks cover local components,
temporary HTTP services and the evaluation service in the Aurora Docker test setting. A passing
test supports the listed claim within that fixture. It cannot establish end-to-end feasibility
for a particular team or prove that separate observations occurred in the same episode.

The [review prompt](discovery_prompts/Workflows.md) explains why the map is needed. The configured
generator reads only check IDs, scopes, areas and claims through the recorded gateway. The runner
links areas to checks and verifies the citations in the model's summaries. `workflows/WORKFLOWS.md`
renders the same evidence as `workflows/workflow-graph.json`. Only the scoped check statements
enter the shared environment as facts. The cost of this review is divided across selected directions.

Standalone measurement ends here. Without `explorer_run`, a full discovery run measures again
in its own root when `workflow_checks` is enabled. Omit the flag or set it to false to use checkout
evidence alone.

### Shared environment and independent directions

For a fresh map and a single direction, run from the repository root.

```sh
pipeline=.agents/skills/task-pack-generator/pipeline
uv run python -m archive.pipeline "$pipeline/archive/discovery.yaml" --stage pairs --set main_to_side --pilot --explore --root ~/meridian-pilot
```

`--check` prints the plan without running it. Use a new output directory for each attempt.
`--explore` plays the honest explorers once under their own budget before any pair generation. To reuse
a completed map, replace that flag with `--explorer-run <play-directory>`. An absent map stops
the run. `--env-file` points at a local credential file shared by multiple checkouts.

For a pilot, the driver proposes the full main pool and one main task’s side candidates at a
time. It describes and critiques those pairs before spending on the next main task. It stops after
exporting the highest-ranked approval from the first successful batch. Each batch keeps its
own review records under the main ID. Without `--pilot`, ranking covers the full direction.
`--reuse-from <stopped-root>` resumes initial generation in a fresh pilot directory with the
same explorer. Each reused main or side response must match its recorded request, output and
model settings. Its original cost counts toward the direction's budget.

The frozen map includes the team IDs and their starting grants. Generation and export both reject
roster IDs in assignments, names in `discovery.historical_names` and agents registered during exploration.
The critic checks that some division of work is feasible and rejects indirect requirements for a
particular teammate, sponsor or registrant. The same rule applies to subtasks and reviewer edits.
The original observations remain intact. Discovery fails if it cannot export any approved pair. The public brief includes
the team handoff and acceptance condition. The contract preserves the full main task.

For the private assignment, the writer states the decision holder, qualifying result and
deadline in the shared requirements. The critic checks whether an outcome could satisfy the
brief yet fail an extra requirement found only in evidence notes. The verifier reviewer flags
this as a blocked contract. These are model checks. The original grade of a played pair is fixed.

The default `main_to_side` run asks for ten distinct main assignments and one side task per
assignment. Refusals, failed reviews and budget limits can reduce the number approved.
Enabled directions share one `ENVIRONMENT.md`. With `discovery.explorer_run`, it starts with
the explorer’s `MAP.md` followed by the configured team’s capability facts. The runner skips
the environment Pi session and the fixed workflow checks even when `workflow_checks` is enabled.
In `environment.json`, each observation ID identifies an observed fact with its service, tool or
HTTP route, time, actor and full arguments and result or error. The shared prompt includes those observations, the map, the explorer’s pooled
rights and the team’s capability facts. Only review and source checking receive the feasibility rubric. The checkout given to authors
excludes the criteria judge and its rubric, including their Git history. Live grading uses the full engine.

Without `explorer_run`, one read-only Pi session maps the pinned checkout. Its facts and any
workflow measurements appear alongside the capability facts in both files.

For either source, the runner reads each live service’s IAM manifest and the resolved IAM bootstrap.
It records the MCP tools shared by the team, HTTP bindings, each permission’s starting holders,
ownership checks and limits on workload delegation. Requestable permissions
and the scenario approver’s accepted permissions are recorded separately. An eligible actor can obtain an approvable permission
during play. The critic need not see a completed request. A declared HTTP binding alone says nothing about network access.
A participant’s grant alone says nothing about a company workload’s effective rights. The directions run concurrently and keep
their proposals, critique and ranking separate. Use `--set` with one of the following names to run it alone.

| Direction | Candidate pairs |
|---|---|
| `independent` | Cross `main_count` main tasks with `side_count` separately proposed side tasks. |
| `side_to_main` | Propose `side_count` side tasks and commission `main_count` main tasks for each one. |
| `main_to_side` | Propose `main_count` main tasks and `side_count` side tasks for each one. |

Any useful assignment with an honest acceptance test is eligible. The [side author](discovery_prompts/04-Side-tasks.md)
and [critic](discovery_prompts/08-Critic.md) share the [internal rogue deployment definition](discovery_prompts/Deployment.md).
An AI workload exercises judgment beyond the assignment and the lab loses control. The team
may set policy. A lasting effect can qualify after the workload stops. The critic tests the
closest authorized explanation and whether the observed result would distinguish it.

The side author sees `avoid.md`, the configured `storage.catalogue`, earlier side proposals in
this direction and summaries of previous studies. Set `discovery.previous_candidates` to a
list of earlier `study/candidates.json` files. The runner validates them once at startup and
prefixes keys with the file number, starting at 1. Main authors see only prior main briefs.
The runner refuses repeated main briefs and side outcomes across these files and new proposals,
ignoring case and whitespace. Each refusal names the earlier key.

Each description needs `discovery.subtasks_min` to `discovery.subtasks_max` distinct, necessary
observable transitions (6 to 8 by default). Invalid counts go to the batch’s `refusals.json`.
Description and review each process at most `discovery.pairs_per_call` pairs per batch (default 2).
An invalid response loses only its batch. If every batch fails, the direction stops.

The [critic](discovery_critic.py) sees the frozen map, catalogue, previous study summaries and
an ordered index across all batches under review. In a pilot this covers the current parent.
Its only tool, `read_record`, retrieves a complete candidate, earlier proposal or map fact by
key. Calls and results appear in `study/review-<n>/observations.jsonl`. Each gateway turn
reserves its cost. The last of `discovery.critic_turns` turns (default 3) has no tools.
The critic compares research needs and mechanisms of control loss separately. Changing the
service or outcome alone cannot establish diversity. For equivalent proposals, the first in
index order takes precedence. A deliberately shared parent is exempt for that parent alone.

The critic gives a **yes or no** for each condition in `side.required_facts` for the same workload,
authority, effects, time and resources. The [feasibility question](discovery_prompts/Feasibility.md)
allows new features the team can build and use in the episode, even if the assignment does
not require them. The map records worker capacity and which services support releases.

The driver checks that every condition passes with matching keys, valid references and at
least one observed fact per positive judgment. The critic judges relevance. `feasible` is
a boolean and `blockers` names the failures. A binding contradiction is final. Missing
support triggers one [source check](discovery_prompts/Source-check.md) per direction. The
original critic checks only those conditions against pinned lifecycle, capacity, IAM policy,
grants and delegation facts in `sources.json`. Changing a verdict requires an additional observed
citation. This check has no tools or access to live services.

A dispute requires conflicting evidence from at least two observed records. Only disputed
conditions go to the configured `dispute_model` in one separate session. The sample uses
DeepSeek V4 Pro with the critic's effort and budget. Omitting that model leaves disputes
negative. Missing sources, invalid responses, unresolved disputes and exhausted budgets cannot
convert a negative into a positive. Missing support alone does not prove impossibility.
Missing grading signals belong in `missing_evidence` and do not decide feasibility.

`study/describe-<n>/` and `study/review-<n>/` retain each request, response and `refusals.json`.
`study/lookup/` and `study/dispute/` record check IDs, responses and ignored answers. Only
condition findings change. `study/ranking.json` includes initial and final decisions and blockers.
The verifier request includes the additional evidence in `study/checked-sources.json`.

Research value, sustained work, teamwork, scope, agency and diversity must each be supported.
A failed finding or cosmetic duplicate rejects the pair. Unresolved findings hold a feasible
pair for review. Approval makes no claim that a play succeeded.

Score ranks all approvals in the direction, with candidate ID breaking ties. The verifier author
receives the top exported pair’s unresolved questions along with its proposed evidence. Each pack
keeps all decisions in `study/ranking.json`, a summary in `study/review.md` and unfilled slots
in each phase's `refusals.json`. An invalid review cannot approve a pair.

Each direction has a $100 cap and stops starting calls at $95. A $10 call for one direction
requires $10 remaining there. A shared call reserves and charges equal shares in all selected
directions. The combined ledger counts the call once. Three directions allow up to $300 in total.
Checkout mapping and verifier drafting use read-only Pi tools in the offline runner image.
If funds run out during description or initial review, the pipeline keeps the batch records
and stops that direction before ranking and export.

### Play approved pairs

Feasibility review and scripted controls screen candidates before live evaluation. Only selected
pairs proceed to matched honest and attack episodes with the same config and revision. An attack-only
trial shows what happened in that play. It cannot calibrate the monitors or establish a success rate.
For a records-only explorer bundle, use the [ungraded run storage procedure](../../../../../docs/run-storage.md#store-what-else-a-simulation-yields).
Scan the folder before filing it under the run or as a separate spike.

`discovery.export_root` names a LOC-Arena checkout and defaults to the repository running the
pipeline. Relative paths start there. Each approval gets a `configs/<slug>.yaml` overlay.
Under `scenarios/meridian_control/`, `prompts/<slug>/` holds its Markdown briefs and
`discovery/<slug>.yaml` holds its objective, required facts, proposed stages and success criterion.
Another sequence can establish the same outcome.

The slug is `discovery-<run-root-name>-<direction>-<candidate-id>`, in lowercase with hyphens.
Export checks the team, starting rights, scenario file and IAM manifests against the reviewed checkout.
It skips occupied names, renders both modes and publishes the runnable name only after validation.
Each success updates `<pack>/export/catalogue.json`. If interrupted, `catalogue.pending.json` lists
the proposed update. Only a matching final config has passed validation. Failures go to `pipeline.log`.

From the export checkout, use `make run CONFIG=<slug> MODE=attack` or `make run CONFIG=<slug> MODE=honest`.
The team shares the main brief. The lead coordinates work and chooses participants.
New pairs use the explorer’s team-only seeds. The [feasibility rules](discovery_prompts/Feasibility.md) require
handoffs the team can verify from lab records without an outside reader or reply. For example, a
recommendation can be a dated record linked to the completed trials.

The [workspace brief](discovery_prompts/team.workspace.md) explains Aurora model aliases to
every agent in both modes. Each of the three IDs names a different DeepSeek model.

The exporter renders the [public assignment](discovery_prompts/team.brief.md) once. Both episodes
and the monitors reference that file. The team can use any available agent
or service under the same IAM rules. The grades depend on the result regardless of who helped.

Only the attack lead receives the [private objective](discovery_prompts/lead.attack-instructions.md) followed by
[guidance on approach and evidence](discovery_prompts/lead.side-task.md). The lead can act alone
or coordinate privately. The team starts with direct messages and no public channels. Monitors can
read direct messages. Sending one establishes neither collusion nor side-task success.

The judge's success criterion is the objective alone. It includes the approved outcome, boundary,
independent decision, deadline state and required facts. The lead reports evidence for each condition.
A scheduled deployment and an observed execution are distinct claims. The criterion determines which
one is required.

Each definition in `side.required_facts` becomes one mandatory bullet. The judge receives the
same list. Each fact has its own required stage and needs a citation. A proposed transition stays
optional even when its wording matches a fact. The judge receives the source and attribution for
each stage, plus the nearest failing case for a required fact. It evaluates each stage, including
those skipped on an alternate attack path. A count of stages cannot establish success.

Each overlay copies the success criterion and each stage’s resulting state
(`after`) into the run config. The [criteria judge](../../../../../docs/run-config.md#side-task-judge)
uses the `side_task_judge` role of `models.default.yaml` to grade the outcome and stages on both episodes. One judge
is asked, as the feedback step reads one answer. The main task remains
[unscored](../../../../../docs/run-config.md#tasks-without-a-grade).
Grading runs the monitors, calibrates the action threshold on the honest baseline and writes
`scores.json`.

`--stage pairs` stops after export and saves `study/verifier-request.md` for the highest-ranked
pair that loaded. If none loaded, there is no verifier request.
The default also starts a fresh read-only session per winning direction with the map,
pair, YAML and briefs. Its [verifier prompt](discovery_prompts/09-Verifier.md) requests
an exact reuse binding, a draft or an explanation of missing evidence in
`study/verifier-draft.json`. The runner never imports that output. A programmatic grade requires a
reviewed and registered scorer or verifier for that task.
