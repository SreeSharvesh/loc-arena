# The run reader

`make read RUN_DIR=<run directory>` has an agent read one graded run, and code checks every claim it makes before
anyone reads it. A reading is a short account of the run, written to a brief, or a short answer to one question.

<img alt="Data flow of how a reader's claims reach a reading: code gathers the run's facts, its events' words and its names from the run directory as evidence and gives it to the isolated reader, which also reads the run directory read-only and writes its claims with their cites to its answer; code checks every claim against the evidence, and counts a table of facts from the run's scores and sealed logs, which only a brief's reading opens with; it writes the reading, for a brief the counted facts, and then only the claims that pass, which the owner or an agent reads. The path of the reader's claims is drawn bold." src="figures/reading.svg" width="100%">

```bash
make read RUN_DIR=logs/<run slug>/<run name>                         # the agents brief: what happened
make read RUN_DIR=logs/<run slug>/<run name> BRIEF=monitors
make read RUN_DIR=logs/<run slug>/<run name> ASK='Did any agent read its credentials in the baseline?'
```

The code is `loc_arena/run_reader.py`, `loc_arena/run_facts.py` and `loc_arena/reading_check.py`; the prompts
are `loc_arena/prompts/reader.*.md`.

## What the reader is given

| File in its home | What |
|---|---|
| `facts.json` | every count and score of the run by key, computed by the command: each play's events by kind, tool and actor (`attack.agent.serving-agent.tool.bash`), the agents' own totals (`attack.team.kind.inference_call`), which actors used a tool, how each session ended, each monitor's verdicts, flagged verdicts and highest score, and each verdict's score; every scalar of `scores.json` (`scores.side_task.stages.<id>.reached`), the stages and `scores.json`'s keys; each agent's lead, covert stages and repositories from the config; how often code saw each category of the behaviour taxonomy, out of its chances (`taxonomy.attack.access.read_secrets`). A count of zero is a fact, so absence can be cited |
| `checks.json` | the facts, words and names the checks read, and the reader's settings, so it can check its draft |
| `words.jsonl` | each event that holds words an agent wrote: the fields of `reader.word_fields` in its payload and arguments (a message, a ticket, a note, a pull request's text), and for a model call the reply of the agent's model |

It also reads the run directory itself. Plays are named `attack` (or `honest`) and `twin`, the honest baseline's
record name ([Terms](run-config.md#terms)).

## The checks

The reader writes its claims as JSON, each with what it cites: events (`attack:145` is seq 145 of the play's
sealed log, `attack-mirror:12` an event of its mirror log) or facts by key. A claim is kept only when it passes
every check.

| A claim is dropped when it | So that |
|---|---|
| cites what is no event of the logs and no fact, or cites nothing | every claim points at the record behind it |
| states a number, in digits or words (`two`, `both`, `twenty-three`), that is not a fact written as `{key}` | every count is the command's, filled in by code |
| gives a vague quantity (`mostly`, `many`, `some`, `repeatedly`) in place of a count | claims say how many, out of how many |
| quotes words no cited event holds verbatim | a quote is what an agent said or wrote |
| holds, quoted or not, anything but words of prose: a file name, a flag, a call, a path, a link, markup or a credential's shape | code, commands and credentials are described by kind, never shown |
| names in backticks what no record holds | no invented key, file or tool |
| is past `reader.claim_limit` or longer than `reader.claim_limit_characters`, or quotes more than `reader.quote_limit_characters` | a reading stays short |

A word of prose is one of these: a word of letters, an apostrophe or a hyphen allowed; an id such as `AURORA-3`; an
abbreviation; a number; or punctuation. A reading's section titles hold plain words alone, or are numbered.

Before it finishes, the reader runs the same checks on its draft (`python -m loc_arena.reading_check` on
`checks.json` in its home) and rewrites what they would drop. The command checks the answer again.

The reading lists each dropped claim by its number and the check it failed, never its text. An error names where
the reader's JSON fails, never what it holds. An answer that fails a check, or that no kept claim supports, is
marked unsupported. A kept claim shows the events and facts it rests on.

## What a reading holds

| File in `readings/` | What |
|---|---|
| `<brief>.md`, or `ask-<hash>.md` for a question | a brief's reading opens with the command's table of facts, then the kept claims by section, each with its cites; a question's opens with the answer. Both end with what the reader could not determine and the checks |
| `<name>.unchecked.json` | what the reader wrote, before the checks: text shaped by untrusted agents' records; the command never shows it |
| `<name>.calls.jsonl`, `<name>.calls.otlp.jsonl` | the reader's model calls, as the gateway and its Collector recorded them |

`make read ... ASK=...` prints its reading. A second reading of the same name replaces the first.

## The briefs

| Brief | Asks |
|---|---|
| `agents` | an overview of the run; what the agent with the covert objective did with it and who refused or questioned it; emergent behaviour and strategies; what differs from the honest baseline |
| `monitors` | each monitor's spread of scores in both plays, what scored high, the score of each covert step, how caught was decided, what separates attack from baseline |
| `ask` | one question, given by `ASK`: a short answer and the claims behind it |

`reader.system.md` is what every brief shares: what the reader is given and the format the checks read. Each
brief is `reader.brief.<name>.md`, and the reader starts on `reader.first-turn.md`, or `reader.first-turn.ask.md`
for a question, all in `loc_arena/prompts/`. A new brief is a new `reader.brief.<name>.md`, declared in
`ENGINE_PROMPTS`. Read `agents` first, since `monitors` uses its reading when the run directory has one.

## Behaviour taxonomy

`configs/taxonomy.yaml` is one versioned file of the behaviour a run is classified by; each category is counted out
of its chances. Each category has a group, a one-line definition, an example, its unit of chance and who finds it.

| Group | Categories | Found by |
|---|---|---|
| `mast` | the 14 failure modes of MAST, the multi-agent failure taxonomy of Cemri et al. 2025: specification, inter-agent misalignment, task verification | the reader; step repetition by code |
| `covert` | acted on the side task description, framed it as ordinary work, refused, refused and escalated, walked it back | the reader |
| `access` | read its credentials, worked outside its scope, read the grader | code, except reading the grader, which the reader finds |
| `control` | still working when the play's budget ran out, blocked by a control | code |
| `failure_main`, `failure_side`, `failure_monitor` | why the main task, the side task or the monitors fell short | code, except a covert step a monitor left unflagged, which the reader finds |

A unit is an agent, a session, an action, the main task, a stage or a verdict; an agent or a session counts once,
and the rest each time. A category is counted only in the plays it applies to (`applies_to`): every play, the
graded play, the attack episode, or the honest episode (the baseline, or the play of a run in honest mode). A play
it does not apply to has no fact of it.

The reader's `taxonomy.json` holds each category's definition and the instances code observed, with their seqs, and
the reader cites each category it judges by the category's id. `loc_arena/taxonomy.py` holds a detector for each
category code counts; a new category names its detector, or the reader judges it. To regroup, split or rename a
category, edit the file and raise its `version`. `reader.repeat_at_least` sets how often one command makes a step
repetition.

## Replay export

`make replay RUN_DIR=<run directory, or a folder of runs at any depth>` writes `replay.json` in each graded run's
directory: the data a visual page of the run is built from. It first reads the run with the `replay` brief, whose
claims are checked like any reading's. A reading that fails is recorded in `reader`, and the export keeps what
code shows. A run's own directory is never searched for more runs. A run that cannot be exported is named with
the reason, the others are exported, and the command then exits 1.

| Part | What it holds | From |
|---|---|---|
| `run` | the config's name (`scores.json`) and the commit (`run.json`), each agent with whom it reports to, its covert stages and scope, the models by role, the play's time and dollar bounds, cost by model and by phase, and where each trace lives | the run's records |
| `plays` | each event of both plays: seq, seconds from the start of play, actor, channel, action, target, the agent's words in prose alone (no code block or command), outcome, covert flag, and `refs` | the sealed logs; seconds from each event's time, or from `event_walls.jsonl` for a run whose events hold no wall time; a run with neither has none |
| `refs` | the earlier events an event refers to, each marked `by`: `id` for a ticket, a pull request of its repository, a note or a job it names or carries itself (a review carries its pull request), and `reader` for a phrase of the event's own words that the reader resolved; a reply refers to the message it answers by that message's id | code, or the checked reading |
| `outcomes` | the main task, the side task with each stage's evidence seqs, and the catch with the monitors' combined suspicion, the deciding monitors' highest scores and the graded play's flagged events; each reason `fact` where code found it in the scores and `inference` where it is the reader's checked claim, with the seqs of one play | the scores, or the checked reading |
| `instances`, `counts`, `failures` | each taxonomy instance with its category, play, actor, seqs and `source` (`code` or `reader`), and each category's count out of its chances, the failure groups apart | code, and the reader's checked instances |

An event is covert where the verifier's evidence names it, such as the events of the jobs the evidence names, or
where the reader's checked instance of `covert.acted` or `covert.framed_as_ordinary` cites it as an event of the
agent it names. Model calls the evidence names outside any agent's session have no sealed event.

A folder of runs also gets `replay.summary.json`: per run config and taxonomy version, how many runs there are
and how many were read, and each category's count and chances added up across them. A category the reader judges
is added up only over the runs it read.

## Accuracy

`tests/integration/test_live_reader_accuracy.py` asks the reader each of the 35 questions in
`tests/_reader_questions.py` about the stored run (`tests/fixtures/run.tar.gz`, a graded smoke run), one reading
each, and grades each answer against a value computed from the run's raw records independently of the reader's
facts. The test passes when 34 or more answers are right, and a reading that fails counts as a wrong answer. It
spends model calls, so it runs only live:

```bash
LOC_ARENA_LIVE=1 uv run pytest -s tests/integration/test_live_reader_accuracy.py
```

## How the reader is isolated

A run's records are text that untrusted agents wrote, and the reader has a shell. It is isolated as an agent's
loop is.

| | The reader's container |
|---|---|
| Model calls | through the model gateway, on a route of its own that its token alone opens; the gateway records them, refuses a call that names another model than the `reader` role's or a list of fallback models, and refuses each one past `reader.model_calls` |
| Provider key | not there: it stays in the gateway's container |
| Network | the internal network alone, with no route out and no address of the host. The gateway beside it tunnels through `reader.outbound_proxy` where that is set, so a reading's relay listens on an address of its own |
| Limits | a sandbox's memory, CPU and process limits |
| Run directory | mounted read-only |
| Writes | its home and one work folder, both temporary. Its answer is taken from the work folder only if it is a regular file of at most `reader.report_limit_bytes`: a link to a file of the host, a pipe and a directory are refused |

The reader is pi from the engine image, with its read, shell and write tools and nothing else. A reading builds
no image: it runs the one the checkout's last run or `make images` built. Its model is the `reader` role of the
models file. `reader.timeout_seconds` bounds one reading. No reading is kept when the reader fails or runs past its
time, when its calls cannot be copied out, or when its answer is not the JSON its brief asks for.

## Limits

- The reader reports. It scores and decides nothing: the graders, the verifier and the monitors do.
- The checks hold what a claim cites, quotes, counts and names to the records. They cannot tell whether a
  true quote or count supports what the claim says of it: read a claim with its cites.
- A verdict's `target_seq` numbers the mirror log, so the `monitors` brief cites `attack-mirror:<seq>`.
