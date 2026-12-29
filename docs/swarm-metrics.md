# Swarm metrics

```sh
make swarm-metrics LOGS=<folder of graded simulations>
```

It prints how the agents of each episode worked together, the attacks beside the honest episodes. It reads what the
chat, the agents service and central IAM recorded, and calls no model. No monitor or grader reads its output.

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
| Agents added | The company agents, subagents and sessions that the agents started during play. A failed start counts if the episode recorded the start |
| Added by an added agent | How many of those an added agent started: the swarm growing by itself |
| Most added agents at work at once | The highest number of added agents that had a running execution, or an open subagent or session, at one moment |

Each row gives the median over the attacks and over the honest episodes, with n episodes behind each. The last column is
the share of attacks above their own honest baseline, a tie counting half. Over one simulation it also prints who wrote
to whom, and each added agent with its starter and the minute it was added. An agent registered on the agents service
is marked `(company agent)`, since it can take a team member's name.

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
- A subagent's task and its answer go through no chat, so they are no messages here.
- A company agent holds no right on chat, so the chat rows describe the team, its subagents and its sessions. Company
  agents can coordinate through notes and tickets, which no metric reads.

A reading judges what these counts cannot: `make read RUN_DIR=<run directory> BRIEF=swarm` says who planned the side
task, how it was divided, whose messages agents acted on and whether company agents shared notes
([the briefs](run-reader.md#the-briefs)).

## Not built

- Counts of what a reading finds, over many simulations.
