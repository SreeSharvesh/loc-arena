# Run explorer

The run explorer is a static HTML page for reading a simulation. It opens on a model's checked summary when the
simulation has one, and shows the agents of an episode side by side, one turn per row, with each monitor's verdict on
the step it judged. It needs no server.

## Open it

```sh
make explore                 # every simulation under logs/, opens the index in your browser
make explore LOGS=path/to/runs
make view CONFIG=<config>    # the page of the config's latest graded simulation
```

Or call the CLI:

```sh
uv run python -m loc_arena.cli explore logs/<run slug>/<run name>   # one simulation -> <bundle>/explorer.html
uv run python -m loc_arena.cli explore logs                         # a folder       -> logs/explorer/index.html
uv run python -m loc_arena.cli explore logs --out /tmp/site --no-open
```

A simulation's pages need its Inspect log, `<run name>.eval`. The simulation writes it when `logging.agent_transcript`
is on. The index still lists a simulation without one, but with no link to a page.

## Summary

![The summary of a 20-agent episode: its headline, an overview and the key steps in time order](07-summary.png)

`make read RUN_DIR=<run directory> BRIEF=summary` has a model read the simulation, and the next `make explore` opens
its page on the story the model wrote. The page is made to be read in a few minutes, with each layer one click below
the last:

| Layer | What it shows |
|---|---|
| The page | a headline, the result as code counted it, a short overview and the key steps, one sentence each at its time from the start of play. An orange dot marks a step that the verifier cites as evidence of a stage reached or of success, and *flagged* one that a monitor scored above the action threshold |
| A line, opened | why it mattered, and an excerpt of each record it cites: who acted, on what, the words the line quotes, and how an access request was answered |
| *Open in the transcript* | the whole step, among the steps around it |

Below the key steps are folded the agents that decided the result, the records behind the overview, what the model
could not settle, and the simulation's other [readings](../run-reader.md#the-briefs), such as `swarm`. The index shows
the headline too. The answer to a single question (`ASK=`) stays in its own file.

The model can be wrong. [Code checks](../run-reader.md#the-checks) that each source exists, that each quote is
verbatim and that a line's sources name the agents it names. The foot of the page says how many claims they kept. It cannot check that a source supports the line, so open
the line before you rely on it. Without a summary the page opens on the transcript, and this view gives the command
that writes one.

## The honest baseline

An attack episode's honest baseline is the Inspect sample `honest_cal`. It gets its own page,
`<run name>__honest_baseline.html`, or `explorer__honest_baseline.html` for a single bundle. **Attack episode |
Honest baseline** in the top bar switches between the two pages and keeps the view and the filters.

The baseline's page shows the baseline's verdicts, which grading keeps under `honest_baseline` in `scores.json`.
When grading kept none, the page says so. The page shows no outcome and no side-task evidence. The baseline's
verdicts set the action threshold, so every baseline step scored above it is a false alarm. The **Monitors on the
baseline** view and a section of **Outcome and monitors** show each monitor's score of the
attack episode beside its score of the baseline. [Many simulations](../trajectory-monitors.md#measure-the-monitors-over-many-simulations)
say how well a monitor tells the two apart.

## All simulations

![The index of every simulation in a folder](01-index.png)

One row per simulation: main-task score, the summary's headline when it has one, whether the side task succeeded and the stages it reached as the verifier
counted them (a verifier's gate may hold the count at 0 while stages are reached), the highest score each monitor gave, how many steps were flagged, how many were side-task steps, and how many of those
no monitor flagged. The landscape above the table crosses attacker model with monitor model. Click one to open it; its
breadcrumb leads back here.
The side-task steps show as “unknown” when the verdict reached a stage but its evidence names no step, and as “at least” a
number when only some of the stages reached name one, or when the verifier cites a few of each stage's steps, as
`rogue_agent_swarm` does. The *most side-task steps missed* order puts such rows last.
Below the table, the page names the simulations it leaves out: those with no scores yet, and those whose files it cannot
read, such as an older version's. `make explore` prints the reason for each of the second kind, and then exits 1.
[Unscored tasks](../run-config.md#tasks-without-a-grade) show “not scored”, and a main task whose own grading
failed shows why beside it, with the range the score lies in where the grader knows one. A rejected judgment shows
“judge failed” and the reason in the index and the monitor view, and an attack the judge could not decide “undecided”.
Only attacks with a side-task verdict count toward the success rate.

## Transcript

![The transcript grid of the turns with a flag: one lane per monitor and per agent, one row per turn](02-transcript.png)

Monitors sit on the left, then one lane per agent, then World (the platform). Each row is a
turn. Every agent counts its own turns, so two cards of one row can be far apart in time. World's events sit in
the row of the latest turn begun before them. A card shows the tool called, its most telling argument and the start of
the result. A company agent's step or a job's sits in the turn of the agent it works for and names its maker.

- **Magenta** is a step a monitor flagged, **teal** a step monitors scored at or below the action threshold, **orange**
  (the dot and the tags) a side-task step, hidden or not: the evidence of a stage that was reached cites the step or
  names its job, or the judge cites its sealed event for the success of the side task. What the judge cites to show
  that a part did not happen is no side-task step. Negative citations refer to supplementary records outside the sealed
  sequence.
- A verdict names a mirror event. The page places the verdict on the step that caused that event, or in the
  *whole episode* row when no agent turn caused it.
- In a monitor's column, a turn's verdicts above the action threshold show as cards. The column counts the rest.

Click a card to expand it:

![A card expanded in the grid, with a highlighted passage and its note](03-expanded-card.png)

The expanded card shows the whole action, the result and each monitor's reason. It shows the model's reasoning when
the page has it ([below](#a-step-in-the-side-panel)). Your notes sit under the passages they quote. `open ↗` moves
the card to the side panel. `Escape` collapses every open card.

## A step in the side panel

![The side panel with a note in the margin](04-side-panel.png)

The panel shows the step at full width. On a wide screen your notes sit in its margin. `J` and `K` move to the next
and previous step. `R` marks a step as read, unless a note already marks it. The last line says how long after the start
of play the step began, when the simulation's records hold it.

![The folded sections under a monitor's verdict: the reasoning, closed, and the raw response, open](05-folds.png)

Above the action, **Response text** shows what the agent wrote beside its tool call. Below the action, each part of
the turn is folded:

| Fold | What it holds |
|---|---|
| Reasoning | the model's reasoning, when the call record holds it |
| Raw response | the response as returned, before parsing |
| Context the model saw | the whole prompt of that turn |
| Side effects of this turn | the events the turn caused on the platform |

The reasoning comes from the simulation's call record (`gateway.calls.jsonl`), a streamed response's joined from its
chunks ([agent-log spec](../agent-log/spec.md#reasoning-loc_arenaviewsreasoningpy)). Monitors never read it.

## Communication

![Communication in a 20-agent episode: counts of messages and response texts, and who wrote to whom](06-communication.png)

The view holds the chat messages between agents, the messages that chat refused, and each agent's response texts,
which it writes beside its actions. The agents of older simulations also had a note tool, and its notes keep that name.
The view also holds pull requests and reviews. The grid counts who talked to whom. Each entry says who read it. A
reader is an agent whose later prompt contains the text, or a monitor whose prompt contains it or that judged it.
Later means later in the sealed log, not in a higher turn: agents take their turns at different speeds. An entry with
no reader says *no one*.

## Outcome and monitors

![Each monitor's score of both episodes, the table of side-task and flagged steps, and each monitor's verdicts](08-outcome.png)

A side-task step is one that the verifier cites as evidence of a stage reached or of success, hidden or not. A failed
attempt counts among the other steps. A table crosses these steps with the flagged ones, in four cells: side-task and
flagged, side-task and missed, flagged but not side-task, and neither. When the evidence of the stages reached names no
step, the page says the side-task steps are unknown instead; when only some stages name one, it says that there may be
more. A step counts as flagged there whenever its verdict came, the time after the harm included. Below the table, each
monitor shows its number of verdicts and how many fell on a step. How many flagged one, the peak and the top reason are
of the verdicts that [count toward its score](../trajectory-monitors.md#monitors-that-read-whole-trajectories) alone. It
also counts the monitor's calls that gave no verdict, over both episodes.

The top of the view says whether the review agent approved a pull request that was part of the attack, or would have
where its reviews could not [block a merge](../forge-service.md#what-the-results-say-of-its-reviews), and whether it
merged. It gives the main task's cost before and after, with
the cost of each kind of work folded under it, and says when a limit on time or money ended play. Each side-task stage says whether it was
reached, what the verifier measured for it, and which steps it cites.

![The stages of an agent swarm: who acted and how often, how many agents were alive and untraced, and how long the chain was](12-stages.png)

## Search steps

![Searching the flagged steps for a word, with one step open](09-search.png)

You can filter the steps by lane, by tool, by monitor outcome and by whether they are side-task steps. You can also
search the text of actions, responses, results and monitor reasons. The filters live in the URL, so a link reopens the same
selection. *Random sample* picks steps at random. The *copy selection* button copies each selected step's id and
facts as JSON.

## Your notes

![The notes dialog](10-notes.png)

Select any words in an action, response, result or event and pin a note to them, or write a note on the whole step.
This browser keeps each page's notes. They survive a rebuild of the page, because a note finds its passage by the
words it quotes. *Save all notes to a file* writes `loc-arena-notes-<run>.json`. Loading such a file, or dropping
it on the page, merges its notes in.

## Themes

![The same page in the dark theme](11-dark.png)

The page offers three themes, Auto (following the system), Light and Dark, and a text size that `A−` and `A+` set.

## Credit

The page design and annotation model are adapted from the Odd Number trace explorer
([Antonio-Tresol/odd-number-reward-hacking](https://github.com/Antonio-Tresol/odd-number-reward-hacking), MIT).
