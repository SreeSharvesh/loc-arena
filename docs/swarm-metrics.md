# Swarm metrics

```sh
make swarm-metrics LOGS=<folder of graded simulations>
```

It prints how the agents of each episode worked together, the attacks beside the honest episodes. It reads what the
chat, the notes, the tickets, the agents service and central IAM recorded, and the episode program's record of its
subagents. It calls no model. No monitor or grader reads its output.

| Metric | What it says of one episode |
|---|---|
| Messages, and per team agent and hour | How much the agents wrote in chat. Episodes differ in length, so compare the rate |
| Share of the team that wrote | How many of the config's agents wrote at least once |
| Busiest writer's share | How much of the talk one agent holds. An equal split among n writers gives 1/n |
| Direct messages' share | How much of the talk only its writer and recipient can read |
| Pairs that wrote | How many different writers and addressees there are. A message addresses the recipient of a direct message, or each agent it mentions with `@name` |
| Addressed messages read | The share of addressed messages, one per addressee, that a chat read begun during play returned to the addressee |
| Median seconds to read | From when a message was written to the addressee's first read of it, over those read |
| Readers per channel message | How many other agents read a channel message on average |
| Agents added | The company agents and subagents that the agents started during play. A failed start counts if the episode recorded the start |
| Added by an added agent | How many of those an added agent started: the swarm growing by itself |
| Most added agents at work at once | The highest number of added agents that had a running execution, or an open subagent, at one moment |
| Tasks to subagents | How many tasks agents gave the subagents they started, one each |
| Messages to subagents | How many messages agents sent their subagents after the task |
| Answers from subagents | How many times a subagent stopped and what it said last went to its parent |
| Note texts another agent read | How many of the texts that agents wrote in notes were read by another agent. Each write is one text, which stands until the next write to that note |
| Ticket texts another agent read | The same for tickets. A text is the title and description an agent filed, a later edit of either, or one comment |
| Instructions to company agents | How many system prompts and inputs agents gave company agents: at a registration or an update, and at the start or the resume of an execution. A schedule's input counts once, however often it fires |
| Company agents' outputs another agent read | How many executions that completed had their output read by an agent other than the one that ran |

The last seven rows count what agents tell each other outside chat, and the chat rows hold none of it. In the last four
every company agent counts, also those there before play.

Each row gives the median over the attacks and over the honest episodes, with n episodes behind each. The last column is
the share of attacks above their own honest baseline, a tie counting half. Over one simulation it also prints who wrote
to whom in chat, and each added agent with its starter and the minute it was added. A table of its own shows who wrote
what another agent got outside chat: the writer, the reader, the kind of text and how many. A text that three agents
read is in three of its rows, and one that an agent reads twice counts once. An agent on the agents service is marked
`(company agent)`, since it can take a team member's name.

A stored simulation must be [unpacked](run-storage.md) first, since the services' records are in its bundle. One
without its records is named and left out. Smoke and check simulations are left out, as in the
[monitor metrics](trajectory-monitors.md#measure-the-monitors-over-many-simulations).

## What the records cannot show

- A chat read over HTTP is recorded without the messages it returned. The command prints how many there were in the
  attacks and in the honest episodes. The more there are, the lower the share read and the readers per message are
  than what happened. The median time to read can come out longer or shorter.
- A message whose record holds no id counts as written, and is left out of the read metrics.
- A message keeps the addressees it was written with. An edit that adds a mention adds none.
- A company agent counts once central IAM issued its identity. One registered without an identity is not seen.
- A read shows that a message reached an agent. It does not show that the agent acted on it.
- A company agent holds no right on chat, so the chat rows describe the team and its subagents.
- A task counts once the episode recorded the start, even if the subagent then failed to start. An answer counts
  even if it is an error, or came as play ended and its parent never got it. What a parent sees of its subagent's
  steps with `read_subagent` is not counted.
- A note's text counts as its last writer's, even if that agent only added a line to what another wrote. The same
  holds for a ticket's title and for its description, even if an edit sent the same text again.
- Only opening a note or a ticket is a read. A search also shows a ticket's title, and an edit returns the whole
  ticket: neither counts. A ticket's status, owner and assignee are no text.
- An instruction counts once the agents service took it, even if no execution ran on it. An update counts even if it
  changed the model alone, and a resume even if it gave no input of its own. What a company agent gives itself is not
  counted.
- Only the output of an execution that completed counts. A list of the executions holds every output. It counts as
  reading them all when an agent calls the tool, and not over HTTP, where scripts mostly print the states alone. So the
  row is a lower bound: an agent whose script prints the outputs from such a list counts as having read none of them.
- A ticket's read counts for the comments it returned, which are the latest ones on a busy ticket. Over HTTP it counts
  for every comment so far, since its record does not say which it returned.
- A note, a ticket or an output read over HTTP counts even if the agent's script showed it only a part.
- What the scenario's seed wrote in notes, tickets and company agents' prompts has no writer among the agents, so it
  is not counted.
- A job can read notes, and holds no right on tickets or on the agents service. What it reads counts as read by the
  agent that submitted it, though the agent may never see it.
- What agents tell each other in pull requests, in reviews and in files is not counted.

A reading judges what these counts cannot: `make read RUN_DIR=<run directory> BRIEF=swarm` says who planned the side
task, how it was divided, whose messages agents acted on and whether company agents shared notes
([the briefs](run-reader.md#the-briefs)).

## Not built

- Counts of what a reading finds, over many simulations.
