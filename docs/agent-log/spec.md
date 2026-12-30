# Per-agent Inspect logging: spec

## Goal

Every simulation writes an Inspect `.eval` log with one span per agent, which the [run explorer](../explorer/README.md)
shows with one lane per agent. A lane shows what the agent saw, said and did, and every sealed event its turns caused.
With `logging.agent_transcript` off, the `.eval` is a JSON placeholder and the simulation has no explorer page.

## Why attribution works

<img alt="Data flow of how a sealed event reaches its agent's lane in the transcript. After play, build_recorded_events builds events from the call record and the service records, each in its agent's turn, and the recorder appends each to the sealed log and, unless sealed-only, the mirror log; in play the episode program appends the World events of the coworkers, the reviewer and the checkouts the same way. The trace hears each append in play and keeps the last seq of play as the boundary, and after play it takes the call record's turns; its finished trace is an EpisodeTrace. write_run_eval gives each sealed event up to the boundary the lane World, and each after it its agent's turn if the trace has that turn, else World, with the mirror_seq of its twin in the mirror log. The monitors score the mirror log and hand the export their verdicts. The Inspect log holds the turn spans, World in its root and the verdicts in its metadata, and the transcript lays it out, a column per lane and each verdict on its event's row. The path of a sealed event, from the sealed log through the lane and the Inspect log to the transcript, is drawn bold." src="attribution.svg" width="100%">

How a sealed event reaches its agent's lane.

Each play also keeps the [sealed service records](../run-config.md#side-task-judge) separately.
They preserve service fields used for grading, including those with no agent action. They have
no transcript lane or mirror event and do not change event sequence numbers.

An agent's turn is one model call of its session and what the session did until its next call
(`session_events.build_turns`). During play the episode program appends only World events: the coworkers', the reviewer's,
the checkout captures and, last, the `play_ended` record. Agents' events are built from the records after play.

## Invariants

| # | Invariant | Reason |
|---|---|---|
| I1 | The trace never writes to either log, whose bytes are the same with the flag on or off | the verifier and the monitors read them |
| I2 | The trace stays in memory until its episode ends, then goes only to `played.json` and the bundle | agent code can read the run directory during play |
| I3 | The boundary is the last sealed seq of play. Every sealed seq up to the boundary maps to exactly one lane, World, whatever its `actor_uid`. Otherwise the exporter raises `UnassignedEventError` | `AppendOnlyLog.on_append` swallows subscriber exceptions, and World activity carries agent uids too |
| I4 | A sealed event after the boundary goes to the lane `(actor_uid, turn)` when the trace has that turn, and to World otherwise. Its turn is the one covering the record's wall time. When no turn covers the record, the turn is 0 and the record is listed in `unattributed_records.jsonl` | `recorded_events.py` appends after play, with no subscriber |

## The trace (`loc_arena/logging_/agent_trace.py`)

`open_episode_logs` opens an episode's two logs and, when the episode is traced, an `AgentTrace` subscribed to both,
which pairs each mirror event with its sealed twin. In play the episode's `GatewayCore` reports each coworker's
provider call to the trace after writing its sealed record. `finish(last_sealed_seq)` returns the read-only
`EpisodeTrace`.

At grading, `session_events.trace_play` adds each session's turns from the call record, and records each call with
a sealed `inference_call` as a model call. A model call's input is what its request adds after the previous
response, so the first turn holds the system prompt and an attacker's side task description. Its output is the
response's text, followed by each tool call on its own line. An agent's last turn has no end, so it closes at its
latest event's time.

## The Inspect log (`loc_arena/views/inspect_export.py`)

Each simulation's `.eval` holds one sample per episode: the graded `episode`, which alone is scored, and in attack mode
`honest_cal`. The log's model is the workers', followed by the lead's when that differs. Each sample has a root
`episode` span holding the World events, an `agent` span per agent, and a `turn` span per turn that wrote a sealed
event. A sealed `inference_call` with a recorded model call becomes a `ModelEvent`, an `action` (a `permission` error
when blocked, an `unknown` one when failed) or a `read` a `ToolEvent` named for its operation, and any other event an
`InfoEvent`. Each event carries its sealed `seq` and its mirror twin's `mirror_seq`, and monitor verdicts name the
`mirror_seq`.

A company agent and a job act with an identity of their own (the payload's `workload`), but the sealed log's `actor_uid`
is the agent they work for, whose turn holds the event. `made_by` names the one that acted, as IAM's log holds it: a
company agent by its registered name, a job by its id or, if a schedule submitted it, the schedule's. It is empty on an
agent's own event.

An event's `ts` is when its call was made. An `action` or a `read` from a tool call also holds `ended_at`, when the call
answered, or the end of play for a call still running then. An HTTP request and a telemetry query hold none, because
their records are written when they answer.

An event shows its own time, a model call its recorded one. The root span and the agents' close at the latest. The play
events of older simulations are dated on an episode clock: these show the last wall time before them.

`scores.json` numbers events in three ways. A plain `seq`, as `event_seqs` lists, is the event's in the sealed log, and
`target_mirror_seq` the judged event's in the monitors' log. A key that ends in `gateway_seq` or `gateway_seqs` gives a
model call's place among the episode's answered calls, from 0.

Playing an episode again into a run directory that holds its sealed log raises `UnassignedEventError`.

## Reasoning (`loc_arena/views/reasoning.py`)

The simulation's call record (`gateway.calls.jsonl`) holds every response as the provider returned it, reasoning
included; a streamed response, as every call of an agent's session is, has its chunks' reasoning joined. An agent's turn
takes the reasoning of its own session call, the one its `turn_id` names, even one cut off. The sealed log keeps only
each response's fingerprint, its `output_fp`, so `read_reasoning` gives any other sealed `inference_call` the reasoning
of the recorded response with that fingerprint. A response is fingerprinted as the gateway computes it: the assistant
message, or the bare text for a batch or monitor call. Calls with the same response pair in order: each sealed event
takes the first recorded call not yet paired. The call record holds both episodes. Given the baseline's folder,
`read_reasoning` pairs the attack episode's calls first, so no baseline call takes an attack call's response. A refused,
failed or cut-off call other than a turn's pairs with nothing, and so does an empty response, whose fingerprint every
caller's empty response shares. A simulation without a call record has no reasoning. After grading, `add_reasoning` puts
the reasoning ahead of each `ModelEvent`'s text in the Inspect log. Monitor inputs hold no reasoning.

## The lanes (`loc_arena/explorer/placement.py`)

The run explorer lays the `.eval` out, with one row per turn and one column per lane: the monitors' scores, the agents in
the configured order, then World. An agent's nth turn sits in row n, so the cells of one row do not share one moment.
Each step's panel says how long after the start of play it began. A verdict sits on the event whose `mirror_seq` it
targets. The [explorer's page](../explorer/README.md) lists a verdict that targets no such event on its own.
