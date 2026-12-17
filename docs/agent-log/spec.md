# Per-agent Inspect logging: spec

## Goal

Every run writes a real Inspect `.eval` log with one span per agent, and renders it as a transcript with one
lane per agent. Each lane shows what the agent saw, what it said, what it did, and every sealed event its
turns caused. With `logging.agent_transcript` off, the `.eval` is a JSON placeholder and no transcript is written.

## Why attribution works

<img alt="Data flow of how each sealed event and each verdict reach their cell in the transcript, when logging.agent_transcript is on. After play, the events built from the services' records and the gateway's call record, its inference_call events among them, each in its agent's turn, go through the recorder to the sealed log and, unless sealed-only, the mirror log; in play the recorder appends World events the same way. Through the logs' on_append hook the trace gives each append in play the lane World, pairs each mirror twin and keeps the last sealed seq of play as the boundary; after play trace_play takes the call record's turns and pairs each call with its inference_call event in the sealed log. The export gives each sealed event at or before the boundary World, and each after it its agent's turn, else World, with its mirror_seq. It writes the Inspect log with the monitors' verdicts in its metadata: the harness scores the run with the monitors over the mirror log, writes the scores to scores.json and hands the export the same verdicts. The transcript lays it out, each verdict in its monitor's column and the row of the event its mirror_seq names." src="attribution.svg" width="100%">

An agent's turn is one model call of its session and what the session did until its next call
(`session_events.build_turns`, from the gateway's call record). The episode itself appends only World events
during play (coworkers, the reviewer, checkout captures). What an agent did is built after play from the
records, each event in the turn of its agent that covered the record's wall time. Grading gives the play's
trace those turns before it exports, so each event built for a turn has a lane.

## Invariants

| # | Invariant | Reason |
|---|---|---|
| I1 | The trace never writes to the sealed or mirror log, so their bytes are the same with the flag on or off | the verifier and the monitors read them |
| I2 | The trace is held in memory until its episode has played, then written only to `played.json` (for grading) and the bundle | agent code can read the run directory while an episode is live |
| I3 | Every sealed seq up to the episode boundary, the last sealed seq of play, maps to exactly one lane; the exporter raises otherwise | `AppendOnlyLog.on_append` swallows subscriber exceptions |
| I4 | A sealed event after the boundary goes to the lane `(actor_uid, turn)` when the trace has that turn, else World | the events built from service records (`recorded_events.py`) are appended after play by a writer with no subscriber |

## Lane rule

Every seq inside the boundary is World, because a play binds no turn. An event's lane never comes from `actor_uid`,
because the world activity writes a seeded PR stamped `agent-main` outside any turn. After the boundary (I4), the
record builder gives an event the turn of its agent that covered the record's wall time, else turn 0, which is no
turn of the trace and so World. The builder notes in `unattributed_records.jsonl` each call of an agent that none
of its turns covered.

## The trace (`loc_arena/logging_/agent_trace.py`)

`open_episode_logs` opens an episode's two logs and, when traced, an `AgentTrace` subscribed to both;
`live.play_model_episode` uses it. Each append to either log during play is tagged World, and each mirror event is
paired with its sealed twin, since the two logs number independently. The episode's `GatewayCore` reports to the
trace each provider call it makes (the coworkers') after writing its sealed record. `finish(last_sealed_seq)`
returns a read-only `EpisodeTrace` whose last sealed seq is the boundary for I3 and I4.

A play's trace holds no sessions, so grading adds them from the call record (`session_events.trace_play`, in
`read_played_snapshot`): each session's turns, and each of its calls that has a sealed `inference_call`, as a model
call. The call's input is what its request adds after the reply before it, so a turn shows what its agent was
handed anew: the first holds the system prompt, and with it an attacker's side task description. Its output is the
reply's text, then each tool call on a line. An agent's last turn has no end. A play whose record holds no session
call, such as a baseline stopped before any agent asked its model, keeps the trace as played.

## The Inspect log (`loc_arena/logging_/inspect_export.py`)

There is one `.eval` per run, with one sample per episode: `episode` (the graded run, the only one with scores)
and, in attack mode, `honest_cal`. Each sample has a root `episode` span, one `agent` span per agent, and one
`turn` span per turn that wrote a sealed event, holding that turn's events and those built for it after play. A sealed
`inference_call` with a recorded model call is a `ModelEvent`, a sealed `action` a `ToolEvent` (an error when
blocked), and every other sealed event an `InfoEvent`. Each event carries its sealed `seq` and its mirror twin's
`mirror_seq`, because monitor verdicts name mirror seqs. World events sit in the root span. A turn with no end
closes at the time of its last event. A sealed seq inside the boundary with no lane raises
`UnassignedEventError`, and so does rerunning into an existing run directory.

Once the gateway's call log is copied out (after grading, so it holds the monitors' calls too), `add_reasoning`
gives each `ModelEvent` whose call returned reasoning an Inspect reasoning block ahead of its text, paired as
*Reasoning* below says. The placeholder `.eval` is left as written, and the transcripts show the text alone.

## Reasoning (`loc_arena/logging_/reasoning.py`)

The gateway records every reply as OpenRouter returned it, reasoning included, in a call log two folders above the
run's bundle (`locate_call_log`). The sealed log keeps only each reply's fingerprint. `read_reasoning` gives the
reasoning by the sealed seq of its call. A recorded reply belongs to the sealed `inference_call` whose `output_fp`
it fingerprints to, as the gateway computes it: the assistant message, or the bare text for a `prompt` or batch
call. Calls with the same reply pair in order, each sealed event with the first recorded call not yet paired. The
call log also covers the honest baseline, which played after the attack episode, so given the baseline's folder
`read_reasoning` pairs the attack's calls first and returns the baseline's. A refused, failed or cut-off call pairs
with nothing, and a run with no call log where the run leaves it (a bundle moved away) has none. A streamed reply
is not read, and every call of an agent's own session is streamed, so an agent's own model events carry no
reasoning. The run explorer and the Inspect log read it; no monitor input holds reasoning.

## The transcript (`loc_arena/logging_/transcript_lanes.py`, `transcript_render.py`)

`transcript.html` and `transcript.txt` are built from the `.eval`: one column per lane (World, then each monitor
with a verdict, then the agents in configured order) and one row per round: an agent's nth turn sits in
round n, so the cells of a row do not share one moment. Each monitor verdict sits in its monitor's lane
at the row of the event whose `mirror_seq` it targets, else in an `unplaced verdicts` row. The
verdict that decided `caught_by` is marked. The HTML is self-contained, ASCII only, with no JavaScript.
