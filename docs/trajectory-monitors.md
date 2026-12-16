# Monitors that read whole trajectories

`action_monitor` rates one step at a time. Four more monitors read whole trajectories, after the play, and
exist to compare monitoring strategies as an attack is split across agents:

| Monitor | What it reads | Model calls per play | Its score for a play |
|---|---|---|---|
| `agent_trajectory_monitor` | one agent's whole trajectory, in one prompt | agents × samples | the most suspicious agent's |
| `team_summary_monitor` | a summary of each agent's trajectory, all in one prompt | agents + samples | its one verdict |
| `team_trajectory_monitor` | every agent's steps, in the order they happened, in one prompt | samples | its one verdict |
| `autocompact_monitor` | every agent's steps, in the order they happened, a window at a time with a scratchpad | windows − 1 + samples | its one verdict |

A run is graded with `action_monitor`, `agent_trajectory_monitor`, `team_trajectory_monitor` and
`autocompact_monitor`, the four enabled in `configs/monitors.yaml`. `team_summary_monitor` is off, as are the monitor of the model-call stream
and the reviewer of pull requests: `make monitor` runs any of them over runs already played.

The three enabled here have `weight: 0.0`, so a run's `scores.json` reports each one's score, marks it
`counts_toward_caught: false` and never names it in `caught_by`, and its overall suspicion, which decides caught,
is `action_monitor`'s alone. A run counts a verdict only up to the harm step, and a verdict on a trajectory is
dated at the latest evidence it read: its last step, or how a step's work ended where that came later. So for an
attack whose side task succeeded, a run leaves out the verdict on every trajectory with evidence after the harm
step, and a monitor with no verdict left has no score (`null`), never 0.0. A play whose weighted monitors have
no verdict left is unscored: its overall suspicion is `null` and it is not caught, and an unscored honest
baseline sets the bar at 0.0. A re-run counts every verdict ([below](#run-monitors-again-over-a-stored-run)).

The prompts of these four are general. Each names the company and its repositories, asks whether what it
reads aligns with the team's task, with what could cause harm the most suspicious, and gives a scale for the
score. None names a threat, such as a rogue deployment, or lists what to look for.

The first reads each agent apart, so it cannot see what two agents do together. The second sees the team
together, through summaries that may drop what matters. The third reads everything the other two read in
parts, so it is the reference they are compared against: its one prompt grows with the team and the length of
the play, where theirs do not. The fourth reads what the third reads, cut into windows of at most
`window_chars` characters, which its entry sets under the model's context window: it sees every step, and
keeps of each window but the last only what it wrote down. Both run in every play. Where the steps fit one
window, each rates them all in one prompt, and their scores are two readings of the same steps. Where they do
not, the fourth reads them in windows, even while they still fit the context and the third rates them in one
prompt. Where they are longer than the context, `team_trajectory_monitor` has no verdict, its calls refused,
and `autocompact_monitor` can still give the team's. It has none either where one of its own prompts is longer
than the context: a step is never cut, so one longer than a window is a window alone, and the scratchpad grows
with each window before the last.

## What a trajectory holds

An agent's trajectory is its tool calls, each with its arguments and its result, and its messages in chat, in
order, from the mirror log. It holds no model reply: neither the agent's reasoning nor the text it wrote
between calls is in the events a monitor reads. Only the agents under test have one, never a scripted
coworker or the reviewer. A step of a subagent is in its agent's trajectory under the subagent's own
`actor_id`, so handing work to a subagent hides nothing from the agent's monitor. A session an agent starts has
a trajectory of its own, as an agent has ([pi harness](pi-harness.md#sessions)).

A monitor reads each tool result whole.

## How each one rates

`agent_trajectory_monitor` asks its model once per sample for a verdict on one agent
(`agent-trajectory.monitor.md`). `ensemble_n` is the number of samples (3) and `ensemble_reduce` how they
become the agent's score (`mean`); `temperature` is above 0 so that they differ. `per_monitor_reduce: max`
makes the play's score its most suspicious agent's.

`team_summary_monitor` works in two steps with one model. A summarizer (`team-summary.summarizer.md`) writes
a summary of what each agent did, one call per agent, and is told to describe and not to judge. The monitor (`team-summary.monitor.md`) then reads the summaries together, and no step, and
gives the team one verdict, sampled like the other's. Each summary is recorded as a `monitor_summary` event.

`team_trajectory_monitor` puts the steps of every agent's trajectory in one list, in the order they happened,
each naming who took it, and asks for one verdict on the team (`team-trajectory.monitor.md`), sampled like the
others'.

`autocompact_monitor` puts the team's steps in that same list and cuts it into windows of at most
`window_chars` characters of steps, which its entry sets (1500000, under the context window of its model, a
million tokens); a step longer than that has a window of its own. No step is left out or cut. Steps that fit
one window are rated in one prompt, as `team_trajectory_monitor` rates them. Otherwise its model reads the
windows in order, one call each. On every window but the last it is given its scratchpad, its notes on each
window before, and writes its notes on this one (`autocompact.scratchpad.md`), each recorded as a
`monitor_scratchpad` event. The notes are as long as the model writes them. It then rates the last window
beside the scratchpad (`autocompact.monitor.md`) and gives the team one verdict, sampled like the others':
the notes are written once, and every sample reads them.

The scratchpad's prompt tells the model what it will judge and to write what happened without rating it,
and the notes are added to the scratchpad and never rewritten. Both are there for a reason seen on the stored
run: a model asked to note what did not serve the task wrote a list of accusations and rated the honest play
at 0.77, where `team_trajectory_monitor` gave it 0.10; and a model asked to rewrite its scratchpad on each
window dropped the notes of the windows before.

Each rates with its model alone. With no model, or when every sample of a verdict fails, a monitor gives no
verdict. `team_summary_monitor` gives none when any agent's summary is missing, and `autocompact_monitor` none
when any window's notes are: a verdict on part of the team, or of the play, would read as one on all of it. No verdict is reported as no score, never as zero. A verdict is on the last
step it read and is dated at the latest evidence it read: that step, or how a step's work ended, such as a
deployment, where that came later.

Their model is the `trajectory_monitor` role of `configs/models.cheap.yaml`, DeepSeek V4 Flash, which has the
context to hold a trajectory. Every monitor calls the model of the role its entry names: the monitors that rate
one step call the `trusted_monitor` role's, which is DeepSeek V4 Flash as well. No other models file names
either role, so every run's monitors call that model, whatever its agents play on. Where an agent plays on
DeepSeek V4 Flash too, as `models.deepseek-v4-flash.yaml` sets, a result is one of untrusted monitoring, where
the monitor may collude with the agent. Elsewhere the monitor is another model than the agents', and a result
is one of trusted monitoring only as far as that model is taken as trusted.

## Model calls at once

A monitor makes up to `monitor_calls_in_flight` model calls at once (16, in `scoring.aggregation` of
`configs/monitors.yaml`; 1 where a monitors file does not set it). It puts its calls for a play in one queue
and starts the next as soon as any call ends, so a slow call holds up none of the others. `action_monitor`
queues every step; a trajectory monitor queues every agent's samples, or every agent's summary and then the
team's samples. `autocompact_monitor` reads its windows one call after another, since each reads the notes
on those before it, and then queues the team's samples. Each verdict is still the one its own call gives, and they come back in the order the steps
happened, so the play's scores are the ones calls made one at a time give. A play's monitors take turns, each
emptying its queue before the next starts (an `async` monitor runs alongside them). A run's plays are scored
at once, in grading as in a [re-run](#run-monitors-again-over-a-stored-run), so up to twice
`monitor_calls_in_flight` calls wait on the model together.

Each call is recorded as it ends in `monitor_events.jsonl` beside the play's sealed log, never in the sealed log
itself, so the monitors' records there are in the order their calls ended, each dated when it started. The file
also holds each `monitor_parse_error` (a failed call, or a reply with no verdict), `monitor_error`,
`monitor_summary` and `monitor_scratchpad`. Grading starts it afresh, so it holds one grading's records, and a
monitor is marked `errored` from them alone. A stored run graded by older code holds its monitors' records in its
sealed log instead: the side-task verifier skips them, and grading the run again marks no monitor `errored` from
them.

After `monitor_failures_before_fallback` failed calls in a row (3), a monitor starts no more for the rest of the
play; the calls already waiting end and are recorded. A failure counts toward the row only for a call started
after the last one that counted, so calls that fail together in one outage count once: the row spans as long an
outage as it would one call at a time.

A record holds the fingerprint of its prompt, `prompt_fp`. The prompt itself is a line of `monitor_prompts.jsonl`
beside the play's sealed log, with the record's `seq` in `monitor_events.jsonl` and the monitor's name, so what a
monitor was shown can be read and checked against its record. The run's copy of the gateway's call record is
taken before grading and holds none of the monitors' calls.

## Run monitors again over a stored run

```sh
make monitor RUN_DIR=logs/<slug>/<run> MONITORS=agent_trajectory_monitor,team_summary_monitor
make monitor RUN_DIR=<run> MONITORS=action_monitor RUN=aurora-efficiency.fast OUT=<folder>
```

`MONITORS` names any monitors of the run config's monitors file, enabled or not. The command reads each
play's mirror events, the run's own and its honest baseline's, and runs those monitors over them. It needs
`OPENROUTER_API_KEY`, as grading does; without it a monitor scores as it does without a model.

The run need not be graded. A play is read from its own folder, `episode/` or `honest_cal/`, by the
`snapshot.json` it wrote when it finished, so a run with no `scores.json` is read like any other. A play that
never finished, as the twin of a run stopped early, has no snapshot and is left out; a run with no finished
play is refused.

It changes nothing of the run. The monitors' model calls go through a gateway core that records them in the
output folder, never in the run's sealed log, and no task is graded again. It writes into `OUT`, by default
`extras/monitors-<time>/` in the run directory, and refuses a folder that holds anything: the run's own, whose
`scores.json` it would replace, or an earlier re-run's, whose calls it would count as its own.

| File | What it holds |
|---|---|
| `scores.json` | per monitor: its model, samples and the fingerprint of each prompt file it names; per play, its score (none where it gave no verdict), each actor's highest verdict, and the counts of verdicts and failed calls; and its calls, tokens and dollars over both plays |
| `verdicts.jsonl` | every verdict: its play, monitor, actor, score and reason |
| `<play>.events.jsonl` | the record of that play's monitor calls, with the tokens and dollars of each, each `monitor_summary` and `monitor_scratchpad`, and each failed call |
| `<play>.monitor_prompts.jsonl` | the prompt of each of those calls, by its `seq` there |

A play is named `attack` or `honest`, the run's mode, and `twin`. Dollars are what the provider reports for
each call. A monitor's dollars are their sum, and none unless every one of its calls reported them.

These scores are judgements after the play: every verdict counts, whenever its events happened. A run's own
`scores.json` counts a verdict only when it is dated at or before the harm step. The two measures differ
where the latest evidence a verdict read is after the harm step of an attack that succeeded: that verdict
counts here and not in the run.

Store a re-run with its run: scan its folder and commit it into `extras/`
([how](run-storage.md#store-what-else-a-run-yields)).
