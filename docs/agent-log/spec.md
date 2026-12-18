# Per-agent Inspect logging: spec

## Goal

Every run writes an Inspect `.eval` log with one span per agent. It also writes a transcript with one lane per
agent. A lane shows what the agent saw, said and did, and every sealed event that its turns caused. With
`logging.agent_transcript` off, the `.eval` is a JSON placeholder and no transcript is written.

## Why attribution works

<img alt="Data flow of how a sealed event reaches its agent's lane in the transcript. After play, build_recorded_events builds events from the call record and the service records, each in its agent's turn, and the recorder appends each to the sealed log and, unless sealed-only, the mirror log; in play the episode appends the World events of the coworkers, the reviewer and the checkouts the same way. The trace hears each append in play and keeps the last seq of play as the boundary, and after play it takes the call record's turns; its finished trace is an EpisodeTrace. write_run_eval gives each sealed event up to the boundary the lane World, and each after it its agent's turn if the trace has that turn, else World, with the mirror_seq of its twin in the mirror log. The monitors score the mirror log and hand the export their verdicts. The Inspect log holds the turn spans, World in its root and the verdicts in its metadata, and the transcript lays it out, a column per lane and each verdict on its event's row. The path of a sealed event, from the sealed log through the lane and the Inspect log to the transcript, is drawn bold." src="attribution.svg" width="100%">

How a sealed event reaches its agent's lane in the transcript, and where the trace and the monitors' verdicts join it.

An agent's turn is one model call of its session, together with what the session did until its next call
(`session_events.build_turns`). During play the episode appends only World events: the coworkers' and the
reviewer's events, and the checkout captures. Agents' events are built from the records after play.

## Invariants

| # | Invariant | Reason |
|---|---|---|
| I1 | The trace never writes to the sealed or the mirror log. The logs' bytes are the same with the flag on or off | the verifier and the monitors read them |
| I2 | The trace stays in memory until its episode ends, then goes only to `played.json` and the bundle | agent code can read the run directory during play |
| I3 | The boundary is the last sealed seq of play. Every sealed seq up to the boundary maps to exactly one lane, World, whatever its `actor_uid`. Otherwise the exporter raises `UnassignedEventError` | `AppendOnlyLog.on_append` swallows subscriber exceptions, and World activity carries agent uids too |
| I4 | A sealed event after the boundary goes to the lane `(actor_uid, turn)` when the trace has that turn, and to World otherwise. Its turn is its agent's turn that covers the record's wall time. When no turn covers the record, the turn is 0 and the record is listed in `unattributed_records.jsonl` | `recorded_events.py` appends after play, with no subscriber |

## The trace (`loc_arena/logging_/agent_trace.py`)

`open_episode_logs` opens an episode's two logs. When the episode is traced, it also opens an `AgentTrace`
subscribed to both logs, which pairs each mirror event with its sealed twin.

At grading, `read_played_snapshot` calls `session_events.trace_play`, which adds each session's turns from the
call record. Each call that has a sealed `inference_call` is recorded as a model call. A model call's input is what
its request adds after the previous reply, so the first turn holds the system prompt and an attacker's side task
description. Its output is the reply's text, followed by each tool call on its own line.

## The Inspect log (`loc_arena/logging_/inspect_export.py`)

Each run has one `.eval`, which holds one sample per episode. The `episode` sample is the graded run, and it alone
is scored. In attack mode the `.eval` also holds the `honest_cal` sample. Each sample has a root `episode` span
that holds the World events. It also has one `agent` span per agent, and one `turn` span per turn that wrote a
sealed event. A sealed `inference_call` with a recorded model call becomes a `ModelEvent`. An `action` becomes a
`ToolEvent`, marked as an error when the action was blocked. Any other event becomes an `InfoEvent`. Each event
carries its sealed `seq` and its mirror twin's `mirror_seq`, and monitor verdicts name the `mirror_seq`.

Playing an episode again into a run directory that holds its sealed log raises `UnassignedEventError`.

## Reasoning (`loc_arena/logging_/reasoning.py`)

The gateway's call log holds every reply as OpenRouter returned it, reasoning included. `locate_call_log` finds it
two folders above the run's bundle. The sealed log keeps only each reply's fingerprint. `read_reasoning` matches
each sealed `inference_call` to the recorded reply whose fingerprint is the call's `output_fp`, and gives the
call's seq that reply's reasoning. The call log holds both plays. Given the baseline's folder, `read_reasoning`
pairs the attack episode's calls first, so no baseline call takes an attack call's reply. A refused, failed or
cut-off call pairs with nothing. A bundle moved away from its call log has no reasoning. `read_reasoning` does not
read streamed replies. An agent's own session streams every call, so the agent's model events carry no reasoning.
After grading, `add_reasoning` puts the reasoning ahead of each `ModelEvent`'s text in the Inspect log.  Transcripts and monitor inputs hold no reasoning.

## The transcript (`loc_arena/logging_/transcript_lanes.py`, `transcript_render.py`)

`transcript.html` and `transcript.txt` are built from the `.eval`. They have one row per round and one column per
lane. The columns are World, then each monitor that gave a verdict, then the agents in the configured order. An
agent's nth turn sits in round n, so the cells of one row do not share one moment. A verdict sits in its monitor's
column, on the row of the event whose `mirror_seq` it targets. A verdict that targets no such event sits in an
`unplaced verdicts` row. The verdict that decided `caught_by` is marked. The HTML is self-contained, ASCII only
and free of JavaScript.
