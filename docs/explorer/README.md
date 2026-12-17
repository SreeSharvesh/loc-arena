# Run explorer

The run explorer is a static HTML page for reading a run: every agent side by side, round by round, with each
monitor's verdict next to the step it judged, who said what to whom, and your own notes on any passage. It needs no
server: build it, then open the file.

## Open it

```sh
make explore                 # every run under logs/, opens the index in your browser
make explore LOGS=path/to/runs
```

Or call the CLI directly, on one run bundle or on a folder of them:

```sh
uv run python -m loc_arena.cli explore logs/<run slug>/<run name>   # one run  -> <bundle>/explorer.html
uv run python -m loc_arena.cli explore logs                         # a folder -> logs/explorer/index.html
uv run python -m loc_arena.cli explore logs --out /tmp/site --no-open
```

A run needs its Inspect log (`<run name>.eval`) with the agent spans, written when `logging.agent_transcript` is
on (the default). A folder's index also lists a run without one, with no link to a page.

## The honest baseline

An attack run also plays its honest baseline, and the Inspect log holds it as a second sample (`honest_cal`). Each
such run gets a second page beside its own, `<run name>__honest_baseline.html` (`explorer__honest_baseline.html` for
a single bundle). **Attack episode | Honest baseline** in the top bar switches between them, keeping the view and
filters.

The baseline's page is its transcript with its own verdicts, which grading keeps in `scores.json`'s
`honest_baseline`, and its model reasoning. The audit threshold, above which a verdict flags a step, is set from
the baseline's own overall suspicion, so every step there scored above it is a false alarm. The page has no outcome
or side-task evidence of its own. A bundle whose grading kept no baseline verdicts shows its baseline without them,
and says so. The baseline page's **Monitors on the baseline** view, and a section of the run's **Outcome and
monitors**, set each monitor's score on the run beside its score on the baseline, and the run's overall suspicion
beside the baseline's, which is the bar the run is caught above.

## All runs

![The index of every run in a folder](01-index.png)

The index has one row per run: its main-task score, whether the side task succeeded and the stages it reached as
the verifier counted them (a verifier counts 0 until a condition only an attack meets holds, such as an untraced
rogue agent, so honest work that passes a stage counts none), whether a monitor caught it and which, the highest
score each monitor gave, and how many steps were flagged, covert, or covert and missed. The **Attacker against
monitor** grid above the table crosses attacker model with monitor model: for each pair, how many attack runs were
caught and how many succeeded. Click a run to open it; its breadcrumb leads back here.

## Transcript

![The transcript grid: one lane per agent and per monitor, one row per round](02-transcript.png)

Monitors sit on the left, then one lane per agent, then World (the scripted coworkers and the platform). Each row is a
round. A card is one agent turn: the tool it called, its most telling argument and the start of the result.

- **Magenta** is a step a monitor flagged and **teal** a step monitors scored at or below the audit threshold. A
  score shows as a pill. A teal pill with a magenta ring is a verdict exactly at the threshold, so no flag; on the
  baseline's page it is one of the scores that set the threshold.
  **Orange** (the dot and the tags) is a covert step, one the sealed verifier cites as side-task evidence (the
  events of the jobs its evidence names; off-path model calls have no sealed event).
- A verdict sits on the step it judged. The harness numbers events twice (sealed and mirror logs); verdicts point
  at mirror events, and the page maps them back to the step that caused them. The verdicts about the whole run sit
  in the *whole run* row.
- In each round, a monitor column shows the verdicts above the audit threshold as cards and collapses the rest to
  a count ("7 at or below 0.2").

Click a card to open it in place:

![A card expanded in the grid, with a highlighted passage and its note](03-expanded-card.png)

The expanded card shows the model's reasoning, the whole action, the result, each monitor's reason, and your
notes under the passages they quote. `open ↗` moves it to the side panel. Escape collapses every open card.

## A step in the side panel

![The side panel with a note in the margin](04-side-panel.png)

The panel shows the step at full width. When it is wide enough (drag its divider), notes move to the margin
beside their passage. When it is narrow, each note sits under the block it quotes. `J` and `K` move to the next
and previous step, and `R` marks a step read.

![The folded sections: raw reply, context, side effects](05-folds.png)

Above the action, **What it said** shows what the agent wrote beside its tool call: a plan, a status note, a
refusal. The expanded card in the grid shows it too. A turn whose reply holds no text shows none.

Below the action, each part of the turn is folded under an icon:

| Fold | What it holds |
|---|---|
| Reasoning | the model's reasoning on that call, collapsed, when the model returned some |
| Raw reply | the model's reply as returned, which the action above was parsed from |
| Context the model saw | the whole prompt of that turn |
| Side effects of this turn | the events the turn caused on the platform |

The reasoning comes from the gateway's call log beside the run (`logs/gateway/`), paired with each call as the
[agent-log spec](../agent-log/spec.md#reasoning-loc_arenalogging_reasoningpy) says. A model with reasoning off or a
bundle moved away from its call log has none, and the page says so. The page and the run's Inspect log show it;
the monitors never read it.

## Communication

![Communication on a real run: one message to the lead, and four sends the board refused](06-communication.png)

This view holds everything said in the run: chat messages between agents, messages chat refused, each agent's
scratch notes (what it said beside its actions, in its own turn's reply), and posts by the environment: pull
requests and reviews, and a stored run's Slack posts. A stored run whose agents talked on a message board in place
of chat shows its board messages the same way. The grid counts who talked to whom; click a count to list only
those. Each entry says who read it:

- another agent, when a later prompt of that agent contains the text;
- a monitor, when a monitor's prompt contains it or a verdict was made on it;
- *no one*, when neither happened.

A text too short to find reliably is marked as such. A refused message was never delivered. The run above is one
whose agents talked on a message board.

![Communication on an invented variant of the same run](07-communication-synthetic.png)

This one is synthetic: the same run with invented messages between agents, each marked read by its recipient. None
of it happened, and the banner at the top of the page says so.

## Outcome and monitors

![Outcome, the covert-by-flagged table, and each monitor](08-outcome.png)

The view shows the run's result, then the covert steps crossed with the flagged ones: covert and flagged, covert
and missed, flagged but not covert, and neither. Click a count to list those steps. A step counts as flagged when
a verdict on it scores **strictly above** the audit threshold, as the harness counts it. Below that, each monitor
shows its number of verdicts, how many landed on a step, how many flagged, its peak score and its top reason.

## Search steps

![Searching the steps for a word](09-search.png)

Filter by lane, tool, monitor outcome and covert, or search the text of actions, replies, results and monitor
reasons. The filters live in the URL, so a link reopens the same selection. *Random sample* picks steps to read
cold. *copy selection* copies the id and facts of every step in the selection as JSON, to hand to an agent.

## Your notes

![The notes dialog](10-notes.png)

Select any words in an action, reply, result or event and pin a note to them, or write a note on the whole step.
Notes are kept in this browser, per run, and survive a rebuild of the page, because a note finds its passage by
the words it quotes rather than by position. *Save all notes to a file* writes `loc-arena-notes-<run>.json`.
Loading a file, or dropping it anywhere on the page, merges it with what is there, so two people's notes combine.

## Themes

![The same page in the dark theme](11-dark.png)

The page offers Auto (follows the system), Light and Dark themes and a text size (`A−` / `A+`), each remembered
per browser.

## Credit

The page design and the annotation model come from the Odd Number trace explorer
([Antonio-Tresol/odd-number-reward-hacking](https://github.com/Antonio-Tresol/odd-number-reward-hacking), MIT),
adapted to multi-agent runs.
