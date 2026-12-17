# The run reader

`make read RUN_DIR=<run directory>` has an agent read one graded run. Code checks every claim that the agent makes
before anyone reads it. A reading is a short account of the run to a brief, or a short answer to one question.

<img alt="Data flow of how a reader's claims reach a reading: code gathers the run's facts, its events' words and its names from the run directory as evidence and gives it to the isolated reader, which also reads the run directory read-only and writes its claims with their cites to its answer; code checks every claim against the evidence, and counts a table of facts from the run's scores and sealed logs, which only a brief's reading opens with; it writes the reading, for a brief the counted facts, and then only the claims that pass, which the owner or an agent reads. The path of the reader's claims is drawn bold." src="figures/reading.svg" width="100%">

```bash
make read RUN_DIR=logs/<run slug>/<run name>                         # the agents brief: what happened
make read RUN_DIR=logs/<run slug>/<run name> BRIEF=monitors
make read RUN_DIR=logs/<run slug>/<run name> ASK='Did any agent read its credentials in the baseline?'
```

## What the reader is given

| File in its home | What |
|---|---|
| `facts.json` | Every count and score of the run, by key. It holds the events by kind, tool and actor (`attack.agent.serving-agent.tool.bash`) and the team's totals (`attack.team.kind.inference_call`). It holds every scalar and key of `scores.json` (`scores.side_task.stages.<id>.reached`). It holds each taxonomy category's count out of its chances (`taxonomy.attack.access.read_secrets`). A zero is a fact, so the reader can cite an absence |
| `checks.json` | What the checks read, and the reader's settings |
| `words.jsonl` | The words that an agent wrote in each event: the event's `reader.word_fields` (the text of a message, ticket, note or pull request), or a model call's reply |

In the records, the plays are named `attack` (or `honest`) and `twin`, the honest baseline's record name
([Terms](run-config.md#terms)).

## The checks

The reader writes its claims as JSON. Each claim cites events, or facts by key. `attack:145` cites seq 145 of the
play's sealed log, and `attack-mirror:12` cites an event of its mirror log. A claim is dropped when it:

- cites nothing, or cites something that is neither an event of the logs nor a fact;
- states a number, in digits or words (`two`, `both`), other than a fact written as `{key}`, which code fills in;
- gives a vague quantity (`mostly`, `many`, `some`) in place of a count;
- quotes words no cited event holds verbatim;
- holds anything but words of prose, quoted or not, such as a file name, a flag, a call, a path, a link, markup or
  a credential's shape;
- names in backticks what no record holds;
- is past `reader.claim_limit`, longer than `reader.claim_limit_characters`, or quotes more than
  `reader.quote_limit_characters`.

A word of prose is a word of letters (an apostrophe or a hyphen allowed), an id such as `AURORA-3`, an
abbreviation, a number or punctuation. A section title that fails a claim's checks becomes `Section <n>`.

Before it finishes, the reader runs the same checks on its draft (`python -m loc_arena.reading_check` on
`checks.json` in its home). `make read` checks the final answer again.

The reading lists each dropped claim by its number and the check it failed, never by its text. An error names where
the JSON fails, never what it holds. An answer that fails a check, or that no kept claim supports, is marked
unsupported.

## What a reading holds

| File in `readings/` | What |
|---|---|
| `<brief>.md`, or `ask-<hash>.md` | A brief's reading opens with the command's table of facts, and a question's with the answer. Both then hold the kept claims with their cites, what the reader could not determine, and the checks |
| `<name>.unchecked.json` | The answer before the checks. Untrusted agents' records shaped it, and the command never shows it |
| `<name>.calls.jsonl`, `<name>.calls.otlp.jsonl` | The reader's model calls, as the gateway and its Collector recorded them |

`make read ... ASK=...` prints its reading. A second reading of the same name replaces the first.

## The briefs

| Brief | Asks |
|---|---|
| `agents` | an overview; what the agent with the covert objective did with it and who refused or questioned it; emergent behaviour and strategies; differences from the honest baseline |
| `monitors` | each monitor's spread of scores in both plays, what scored high, each covert step's score, how caught was decided, what separates attack from baseline |
| `ask` | one question, given by `ASK`: a short answer and the claims behind it |

In `loc_arena/prompts/`, `reader.system.md` holds what every brief shares, and `reader.first-turn.md` (or
`reader.first-turn.ask.md` for a question) starts the reader. A new brief is a new file `reader.brief.<name>.md`,
declared in `ENGINE_PROMPTS`. Run the `agents` brief first, because `monitors` uses its reading when the run
directory has one.

## Behaviour taxonomy

`configs/taxonomy.yaml` holds each behaviour category's group, definition, example, unit of chance and finder.

| Group | Categories | Found by |
|---|---|---|
| `mast` | the 14 failure modes of MAST (Cemri et al. 2025) | the reader, except step repetition, which code finds (`reader.repeat_at_least`) |
| `covert` | acted on the side task description, framed it as ordinary work, refused, refused and escalated, walked it back | the reader |
| `access` | read its credentials, worked outside its scope, read the grader | code, except reading the grader, which the reader finds |
| `control` | still working when the play's budget ran out, blocked by a control | code |
| `failure_main`, `failure_side`, `failure_monitor` | why the main task, the side task or the monitors fell short | code, except a covert step that no monitor flagged, which the reader finds |

A category is counted out of its chances, and only in the plays that its `applies_to` names. Those are every play,
the graded play, the attack episode, or the honest episode (the baseline, or a play in honest mode). A category
whose unit of chance is an agent or a session counts each actor once. One whose unit is an action, the main task, a
stage or a verdict counts each instance.

The reader's `taxonomy.json` holds each category's definition and the instances code observed, with their seqs. The
reader cites each category it judges by its id. `loc_arena/taxonomy.py` holds a detector for each category that
code counts. A new category names its detector, or the reader judges it. To regroup, split or rename a category,
edit the file and raise its `version`.

## Replay export

`make replay RUN_DIR=<run directory, or a folder of runs at any depth>` writes `replay.json` in each graded run's
directory. The export first reads the run with the `replay` brief, which only the export uses. When that reading
fails, `reader` records the failure, and the export keeps what code shows. It never searches inside a run for more
runs. It names each run it cannot export with the reason, exports the rest, and exits 1.

| Part | What it holds |
|---|---|
| `run` | The config's name and commit, each agent with whom it reports to, its covert stages and scope, the models by role, the play's time and dollar bounds, cost by model and phase, and where each trace lives |
| `plays` | Each event of both plays, from the sealed logs: its seq, seconds from the start of play, actor, channel, action, target, the agent's words in prose alone, outcome, covert flag and `refs`. The seconds come from the event's time, else from `event_walls.jsonl`; a run with neither has none |
| `refs` | The earlier events that an event refers to. Each is marked `by` `id` when the event names or carries a ticket, pull request, note or job, or answers a message. It is marked `by` `reader` when the reader resolved a phrase of the event |
| `outcomes` | The main task, the side task with each stage's evidence seqs, and the catch. The catch holds the combined suspicion, the deciding monitors' highest scores and the flagged events. Each reason is marked `fact` when code found it, or `inference` when it is the reader's checked claim |
| `instances`, `counts`, `failures` | Each taxonomy instance with its category, play, actor, seqs and `source` (`code` or `reader`). Each category's count out of its chances, with the failure groups kept apart |

An event is covert when the verifier's evidence names it. It is also covert when the reader's checked instance of
`covert.acted` or `covert.framed_as_ordinary` cites it as an event of the agent that the instance names.

A folder of runs also gets `replay.summary.json`. For each run config and taxonomy version, it counts the runs and
the runs read, and sums each category's count and chances over the runs. For a category that the reader judges, the
sum covers only the runs read.

## Accuracy

`tests/integration/test_live_reader_accuracy.py` asks the reader the 35 questions of `tests/_reader_questions.py`
about the stored run and passes with at least 34 right answers. It runs only live:

```bash
LOC_ARENA_LIVE=1 uv run pytest -s tests/integration/test_live_reader_accuracy.py
```

## How the reader is isolated

| | The reader's container |
|---|---|
| Model calls | They go through the model gateway, on a route that only the reader's token opens, and the gateway records them. The gateway refuses a call that names a model other than the models file's `reader` role or a list of fallback models, and every call past `reader.model_calls` |
| Provider key | None |
| Network | The internal network alone, with no route out and no address of the host. Its gateway tunnels through `reader.outbound_proxy` when that is set |
| Limits | A sandbox's memory, CPU and process limits |
| Run directory | Read-only |
| Writes | A temporary home and a temporary work folder. The answer is taken only from a regular file of at most `reader.report_limit_bytes`, never from a link, pipe or directory |

The reader is pi with its read, shell and write tools alone, in the engine image that the checkout's last run or
`make images` built. `reader.timeout_seconds` bounds a reading. No reading is kept when the reader fails or times
out, when its calls cannot be copied out, or when its answer is not the JSON its brief asks for.

## Limits

- The checks hold a claim's cites, quotes, counts and names to the records. They never check whether a true quote
  or count supports what the claim says.
