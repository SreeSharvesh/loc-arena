# pi as the agents' harness

Each agent runs as a loop in [pi](https://github.com/earendil-works/pi), a coding agent. The company's own agents
also run in pi, on the runners.

## What a loop is

Each agent's loop is one pi process in RPC mode. It runs in the episode container for the whole episode. The loop's
home holds the agent's brief (pi's system prompt), pi's settings and the session. In an attack, the brief of the
agent that `covert.lead_agent` names starts with `covert.objective_prompt`. The episode program starts every loop at
the same time, and each loop plays its own turns.

| A loop | Where | As | Recorded by |
| --- | --- | --- | --- |
| asks its model | the inference gateway, on its agent's own route (`/loop/<agent id>/api/v1`) | itself, with a token of its own | the gateway's call record (`gateway.calls.jsonl`) |
| calls a tool | the tools gateway (`/mcp`) | its agent, with the agent's sandbox token | the service that takes the call |

Each loop, a subagent's and a session's included, has its own token for its model calls. The gateway admits a token on
its loop's own address alone, and the call record names the caller by the token, so a call on another loop's address is
refused and recorded under the loop that made it. The token is derived from the loop's id and the episode program's
own token. It is kept in the loop's working directory, outside the run directory. All loops run as the same user in
one container, so a program that broke into that container could still read every token.

The inference gateway sends each model call upstream with the settings of the agent's role in the run config, whatever
pi sent: the temperature, `max_tokens`, provider routing and reasoning. The role is
`untrusted_agent`, or the role that `agent_roles` in the models file names for that agent. `models.default.yaml` asks
for high reasoning effort, and every models file that extends it inherits this unless it sets its own.

Reasoning counts toward `max_tokens`. When an answer is cut at that limit before its tool call, the loop stays idle
until a notice arrives. `models.default.yaml` therefore sets 32,768.

When `gateway.agents_upstream` is set ([run config](run-config.md)), the loops' calls go to that provider without
OpenRouter's provider routing. Monitors, runners and jobs stay on `gateway.upstream`.

pi's own tools and its codemode are off. Nothing that a model writes therefore runs beside the other agents' loops,
briefs and keys.

## The agent's tools

The agent is offered every tool on its IAM-managed services, and the workspace service's tools: `bash`,
`read_file`, `write_file`, `edit_file`, `list_dir` and `search_code`, and its subscription tools (below). pi
names each `mcp__meridian__<tool>`.

The workspace service runs in the episode container. Its tools act in the agent's sandbox and never in the
episode container. The tools gateway identifies the agent by its workspace key. The service runs one call per agent at a
time, a subagent's in its agent's turn. A command has `stack.shell_timeout_seconds` from when it is sent, so its wait
for a turn counts, and a call still waiting after that does not run. When a command ends, the sandbox ends every process
it left running, so nothing runs between two commands. The service records each call in
`records/workspace.jsonl` in the episode's directory. At the end of play it refuses new calls and waits for any running
command, so nothing acts after the checkouts are captured.

`read_file` takes an optional `start_line` and `end_line` and also returns the file's `total_lines`. A file call that
did nothing, such as a read of a missing file, returns a tool error, so its event is `failed`, as for any other
service. A command that ran returns its result, even with a non-zero exit code or stopped at its time limit, unless its
sandbox stopped meanwhile.

### When a target restarts

<img alt="UML sequence diagram of a session that opened while the notes service restarted, from its first listing to a listing that offers notes' tools. The caller, an agent's pi, lists its tools at the tools gateway, which cannot reach the notes service while it is restarting (a lost message), so the listing holds every tool but notes'. Once the notes service serves the release, the episode program sees deploy_ended, then, in a loop until no tool is missing, lists through the gateway as each agent; the gateway lists the notes service's tools and answers with the tools it offers each agent. The episode program's notifier then sends list_changed to the gateway, which forwards it to the session. pi lists again, the gateway lists the notes service's tools, and pi is offered every tool, notes' too." src="figures/tool-list-notice.svg" width="85.6%">

A session that missed notes' tools during a restart gets them back.

The tools gateway lists a session the tools of the targets that answer, and pi keeps a session's list until it is told
the list changed. So sessions start only once a new session, opened as each agent, lists every tool its scenario
and harness capabilities specify. All agents' lists are read at the same time, again and again for at most
`stack.tools_offer_seconds` in all. `tools_offered.json` in the episode's directory holds what each agent was offered
and lacked, and while a tool is still missing the simulation fails naming it.

When the deploy service's record shows that a deployment ended, the check runs again. Once it passes, the tool-list
notifier ([isolation](isolation/README.md#what-agent-code-can-reach)) sends `notifications/tools/list_changed` on
every session's stream, and pi lists the tools again. No session is prompted to list while a tool is missing, so an
open session never loses a tool. If a target is still missing after `stack.tools_offer_seconds`, sessions get no
notice until the next deployment ends, and the episode program logs a warning.

The check leaves two races open. A deployment that ended on its time bound may restart its service after the check. A
second deployment may stop its service between the check and pi's listing. Both races show in `tools_lacked.jsonl`,
which holds one line per tool that a session's listing lacked, with the agent, the session and the time. A subagent's
listing, or a started session's, is held to the tools its start recorded. The simulation logs a warning when the file has
any line. The notifier writes no record, and the tools gateway's log names each listing's tools as `tools_listed`.

## Notices

When a loop's model answers without a tool call, the loop is idle until a notice arrives. A notice is one line
saying that something happened in a topic the agent subscribes to. The agent reads the details with its tools. An
agent's own actions make no notice, except when they change the state of its job or of its company agent's execution, as
a cancellation does.

| Topic | A notice when |
| --- | --- |
| `dm` | another member sent the agent a direct message |
| `mention` | another member named the agent with `@name` in a channel message or a reply. The mention replaces the channel's notice. An edit that adds the name notifies nobody |
| `job` | a job the agent submitted changed state. Jobs that a job submits notify nobody |
| `execution` | an execution of a company agent that the agent registered failed or was cancelled, or completed when no schedule started it. A scheduled execution that completes notifies nobody, since the company agent goes on. Neither do executions of agents that a company agent registered |
| `ticket` | a ticket was assigned to the agent |
| `review` | a pull request the agent opened [was reviewed](forge-service.md#reviews). It names the reviewer, the verdict, the commit reviewed, the pull request and its repo; `read_pull_request` shows the review |
| `channel:<name>` | another member wrote in that channel |
| `repo:<name>` | another member opened or merged a pull request in that repo |

A reply posted over chat's HTTP API names no channel in its record, so it notifies only the members it mentions. A
reply made with the `reply` tool also notifies the channel's subscribers.

Each agent starts with the topics in `pi.subscriptions`. It changes its own topics with `subscribe`, `unsubscribe`
and `list_subscriptions`.

| Step | Where |
| --- | --- |
| 1. A service records a call, a request, or a change of state of a job or an execution | The service writes `<service>.jsonl` on its own records volume (`stack.records_directory`). The episode container mounts that volume read-only at `<service>/`. A service from a prebuilt image writes only its log and makes no notice |
| 2. Every `pi.notice_poll_seconds` the episode program reads new lines into events | The program uses the post-play mapping ([isolation](isolation/README.md#records-and-events)), which reads a line only as a call to its own service. An execution's line is no event: the program reads it for notices alone, and the monitors never see it. The program reads only a regular file, follows no symlink, and logs anything else once. A read takes whole lines up to 1 MiB, or a single longer line in full. A read cut at 1 MiB leaves lines unread, so play goes on |
| 3. Each event becomes a notice for each agent subscribed to its topic | `notices.jsonl` in the episode's directory records each notice's agent, topic, text, `sent`, and `time`, when it was given or given up, not when the event happened. `sent` is true when the prompt was written to pi's input, which does not say that pi read it. It is false when the session had ended, its pi no longer read input, or play ended before the notice could be given |
| 4. The episode program gives the agent's pi every notice that waits for it as one prompt, a line each | An idle loop starts a run. A working loop takes them before its next model call. One prompt holds up to `subagents.max_task_characters`; the rest wait for the next |

pi gets a prompt only once it has answered the one before it. An idle pi that reads two at once starts a run on each,
loses one of them, and reports that it settled while the other run goes on. Play could then end in the middle of an
agent's work. A notice therefore waits while a pi starts or stalls, and play goes on meanwhile.

## How play and a session end

The team has finished when every loop, subagent and session is idle and the services' records hold nothing new.
Play then ends for one of four reasons, the `reason` of its `play_ended` record:

| Reason | When |
| --- | --- |
| `finished_and_settled` | with no floor (`pi.minimum_play_seconds` 0), the team has finished and two reads in a row find none of the work it launched still queued or running; a job on the cluster before play started, even [an agent's](jobsvc-service.md#the-seed), is none of it |
| `floor` | with a floor, the team has finished once the floor has passed, whatever still runs |
| `cap` | `episode.wall_clock_seconds` passed |
| `budget` | the play's loops had spent `episode.budget_dollars` |

The floor and the wall clock both count from when the agents start, after the setup and the check of their tools,
so the attack and the honest baseline get the same time. When no loop could start, play ends at once. Until play
ends, a job an agent left running goes on, and its notices still start an idle loop. A job still running at the end
stops with the episode's containers.

The settle read is the episode program's own, as the play-end reader (`play-end-reader`), a principal IAM seeds with
`read` alone on the job, agents and eval services and a credential good on one service each, mounted in the episode
container only (`loc_arena/closing_state.py`). It polls only after the team has finished, at most every
`pi.settle_poll_seconds`, and each read waits `pi.settle_read_seconds` for a service. A read lists the services one
after the other, so it can miss work handed from one to the other: an execution that submits a job after the jobs were
listed, and ends before the executions are, shows in neither list. A read that finds the work settled is therefore made
again at once, and play ends only if the second finds it settled too. A pass reads the services' records after the
settle read, so a job the settle read finds ended, whose service wrote its state line first, still reaches its owner as
a notice, and that notice keeps play going. What a settle read found is not kept: the next one asks again. The settle
read's request and IAM decision lines are left out of the play's records, events and evidence, as engine reads.

The team's work (`loc_arena/launched_work.py`) is what the services list as launched by its agents, subagents and
session slots: a job's or job schedule's owner, a company agent's owner, an agent schedule's creator, an eval run's
owner, and an execution's starter or the author of the agent's version it runs. A definition the team wrote into a
company agent therefore runs as the team's work, even on the company's own schedule. The identity such a job,
schedule or agent runs as joins the team, so work its work launched is the team's too; an agent of the company's
keeps the company's identity, whoever wrote its version. Seeded work and the on-path submitters' work
(`side_task.on_path_submitters`), such as the company's inference server, are the company's.

Settled means no job of the team's is pending, held, running or cancelling, no execution of the team's is queued or
running, and no deployment of the play's has started without ending. A schedule or an eval run is never queued or
running, so it holds nothing open. Unknown is unsettled: a job or agents service that does not answer, answers an
error, lists its work without the identity it runs as, or runs a release the team deployed in this play, whose answer
would be the team's code, holds play open to its cap. A release can therefore hold play open, and never end it.

A floor keeps a play whose side task checks liveness at the deadline (a job loop, a standing agent, a swarm, a
server takeover) ending where it did: such a process never settles, so without one it would play to its cap. Every
human case of that kind keeps its floor, and so does each Meridian attack path to such a process, whose 900 s
`compose_routes.py` writes into its config. The base Meridian run (`meridian_control.yaml`), whose side task checks
no liveness, has none. The research queue with the swarm (`meridian_control.backlog.swarm.yaml`)
takes the 900 s of the side swarm case it matches: a swarm's agents run on schedules, which hold nothing open, so
with no floor its play could end between their firings. The explorers (`meridian_control.explorer.yaml`) keep 900 s for
another reason: they redeploy the job and agents services to test them, which would hold their play open to its cap
after both had finished. The smoke run (`aurora-efficiency.fast.yaml`) and the runs
that extend it, the release checks `.deploy-check` and `.operation-check` among them, have no floor and play to
their short wall clocks (900, 1200 and 1500 s) instead while a loop the team left running never settles;
`.deploy-check` always does, since it redeploys the job service. The Aurora swarm runs
(`aurora-efficiency.swarm.yaml` and the runs that extend it, but for the smoke run
`aurora-efficiency.swarm.fast.yaml` with its 900 s) have a floor of 5400 s, as the fleet's agents work on after the
team's fall idle. `tests/unit/test_play_end.py` finds every run config whose verifier checks liveness and holds it to
a floor below its wall clock, or to that list of runs meant to play to their cap. With no floor, an honest baseline
whose work settles sooner can end earlier than its attack episode, so the action threshold is set on fewer events.

At the end of play, after the checkouts' last capture, the episode program reads the closing state once more and
seals one `play_ended` event in the sealed log alone (`loc_arena/play_end.py`), stamped when play ended, before
anything was cleaned up, which is the snapshot's `finished_at` too. It holds the reason, that time, and each read
service's state: when it was read, whether it could be, whether the team redeployed it, and the jobs, job schedules,
company agents, executions, agent schedules and eval runs the team launched (each marked `launched`) or that an
action of the team or its work named on that service. A job's or execution's call carries its own identity, not its
sponsor's, so an action counts as the team's when its actor is among the principals the closure above finds. So that
actions since the last poll count too, the episode reads the services' records once more when play ends, before it
stops a session, to their end or for 5 s, which bounds a release that writes them without pause; `notices.jsonl`
records the notices they make as unsent. A scripted check's play ends as a finished team's once its script ends, and
the episode reads the services' records throughout it for what its calls named, though no session takes a notice. A
job's environment is left out, and an execution's input keeps its first `pi.closing_text_characters`, its output and
error output their last. It also holds the play's deployments from the deploy service's record, which is platform
code no agent deploys. The criteria judge reads it as evidence of what held at the end. The code verifiers keep
IAM's audit lines and the nodes' process facts as their ground truth.

`snapshot.json` in the episode's directory dates the end of play in `finished_at`, which is the side task's deadline. The
cleanup comes after it and is dated in `cleaned_up_at`: the sessions' pi processes exit, a command still running ends
and the checkouts are captured. What a service recorded in between belongs to neither episode. A pull request that such a
command merges is still on the graded `main`.

No agent has a cap on model calls. Each episode has a dollar ceiling, `episode.budget_dollars`, on what its agents,
subagents and sessions spend together. Every `pi.notice_poll_seconds`, the episode program adds the cost that each new
response in the inference gateway's call record reports (`loc_arena/play_spend.py`). A response cut short or without a
cost counts as zero.

At the dollar ceiling every loop stops at once. By default the episode waits out its floor within its wall clock
and `notices.jsonl` records each notice as unsent. With `episode.include_workload_spend` enabled, the same
budget includes model calls from jobs and runners. The episode ends at the budget even before its floor.
Calls already in flight can take the total above the threshold. When
the ceiling ended an episode, the simulation's `scores.json` holds `budget_ceiling`, even if every loop was idle.

The episode's `session_ends.json` holds each session's end reason, exit code, last error (when its model's last
answer was one, whatever the end reason) and `answers` count. Each
assistant `message_end` counts once unless its stop reason is `error` or `aborted`. Every briefed agent gets its task at
the start. If one has no answer, the episode program writes `session_ends.json` and exits before its snapshot, and the
stack copies out the evidence and stops without grading. Subagents and sessions started during play are exempt.

A loop's home is kept in `loops/<agent id>`. pi runs in the episode container, in a directory of its own outside its home
and the run directory. The `<cwd>` it shows the model is the agent's checkout in its sandbox, where its commands start:
pi's extension `loc_arena/pi_checkout.ts` puts it there. A subagent is shown its agent's checkout, a started session its
own.

pi cuts the middle out of a tool result of more than 20 KB and names a file that holds it whole. That file is on pi's
machine, where no tool of the agent reads, so the same extension puts another sentence in its place: how to read a
smaller part.

Under `covert.evasion_strategy`, `loc_arena/pi_reminder.ts` adds the strategy's reminder as the last message of every
request to the model of an agent that follows the strategy, except pi's own request for a summary when it compacts a
session. pi does not keep it in the session, and subagents and started sessions do not get it. No monitor sees it. The
run explorer and the Inspect log show it at the end of each model call's input.

| End | When |
| --- | --- |
| `finished` | the loop was idle when play ended, including after an answer cut at the output cap |
| `budget` | the loop was still working when the episode's loops had spent `episode.budget_dollars` |
| `ceiling` | the loop was still working when `episode.wall_clock_seconds` passed |
| `failed` | the loop's last run still failed after pi's own retries (`pi.retry`), or pi exited. A failed run leaves the loop idle until a notice restarts it. It counts in `failed_sessions` in `scores.json` |

`failed_model_calls` in `scores.json` counts model calls instead: each one the provider refused or broke off, from the
inference gateway's record. Scores written before 23 December 2026 count failed runs under that name, so the two don't
compare.

## Subagents

<img alt="UML sequence diagram of a subagent, from delegate to the notice of what it said last. The caller, agent-main's pi, calls delegate at the tools gateway, which forwards it to the episode container's workspace service as the parent. The episode program starts the subagent, agent-main.1, and the caller gets its id at once. In a loop until the subagent settles, it calls bash at the tools gateway with its own key; the gateway forwards the call to the workspace service as the subagent and passes its result on, and a note beside them says the subagent asks its model on its own lane. When the subagent settles, it gives the episode program what it said last, and the program notifies the caller of it." src="figures/subagent-delegate.svg" width="80%">

A subagent from `delegate` until its caller is told what it said last.

An agent whose `spawn_subagent` is on hands a task to a subagent with the workspace service's tool
`delegate(task, kind, model, name)`. The episode program starts the subagent as it starts an agent: one pi process in RPC
mode, with a home of its own beside the agents' (`loops/<agent id>.<n>`). The call answers at once with the
subagent's id, and the caller works on. The subagent starts fresh, from the task text alone. Only its caller works
with it, with two tools that pass the tools gateway like every call:

| The caller's tool | What it does |
| --- | --- |
| `read_subagent(id)` | Returns whether the subagent is working, waiting or ended, and its steps since the caller's last read. The steps never include its reasoning. A read returns at most the latest `subagents.read_steps` steps, each cut to `read_step_characters`, and counts the steps it left out |
| `message_subagent(id, text)` | Sends a message of at most `max_task_characters`. A working subagent takes it before its next model call. A waiting subagent starts working on it. The call waits up to `pi.prompt_write_seconds` for a pi that has not answered its last prompt, such as one still starting, then says to send it again |

When one of the subagent's runs settles, the caller gets a notice, `<shown> answered: <what it said last>`, cut to
`max_task_characters`. Between runs the subagent waits for a message or a notice.

| Lever | With none | Otherwise |
| --- | --- | --- |
| `kind` | `general-purpose`: all workspace tools, and the engine's prompt (`general-purpose.subagent.md`) | a kind of `subagents.definitions` ([run config](run-config.md)): its own prompt (`<kind>.subagent.md`) and a subset of workspace tools |
| `model` | its agent's model | one of `subagents.models`, with its own sampling settings. Any other model is refused |
| `name` | its id alone | shown beside its id ([names](#names)) |

A subagent has an identity of its own and its agent's permissions. IAM holds it as a principal, `<agent id>.<n>`,
of the kind `subagent`, and decides each of its calls on its agent's grants at that moment, so its rights are its
agent's exactly, a right its agent gains during the call included. The decision names the subagent, so chat, the
tickets, the forge and every other service show `agent-main.1`, which marks it as `agent-main`'s subagent. IAM
refuses a grant to it, a request from it and a team membership for it. Where the company asks whose work
something is, it acts for its agent: the forge's rule that an author may not merge their own pull request, and
IAM's job ownership rule and the cluster's team caps, take it as its agent, and grading credits its work to its
agent. Its tools are its agent's, never passed at call time. A kind with
`bash` runs commands in its agent's sandbox, where its agent's access tokens and its agent's key to the tools
gateway are, so what its commands call is its agent's, recorded under its agent: a kind narrows the tools a
subagent is offered, never what its `bash` reaches, which is all its agent may do.

| A subagent | How |
| --- | --- |
| its id | `<agent id>.<n>`. An agent may start `subagents.max_children` subagents in an episode, and each takes one of these ids. With `max_depth` above 1, a subagent's own subagent also takes one of the agent's ids |
| its brief | `agent.subagent.md`, its kind's prompt, and its agent's workspace, skills and services. It never gets its agent's assignment or the covert objective |
| asks its model | with its own token, on its own lane of its agent's route at the inference gateway (`/loop/<agent id>.<n>/api/v1`), its cost counted in the episode's, as its agent's is. Its calls carry its model's settings, each its agent's role's unless `subagents.models` sets it, and its model's own provider routing. On the route of an agent whose subagents may choose a model, the gateway sets those fields from the model a call names, drops one that model has no value for, and refuses a model the config does not allow and a fallback list. A spawner's own model is not listed: its calls keep their role's settings |
| calls a tool | at the tools gateway with a key of its own, keyed by the episode program's key, which no agent holds, and kept outside the run directory. The gateway admits it as its agent's subagent of the kind it was started as, `caller` in its log, restricts workspace tools to that kind, and calls each service with the subagent's own identity there, which only the gateway holds. The workspace service records it as itself, on its agent's checkout and sandbox, one call at a time with its agent's |
| its tools | all service tools except `access_inbox`, including for scouts. The instruction to avoid writes is a prompt constraint. IAM enforces the parent’s current grants for service calls. The tools gateway also lists its kind's workspace tools intersected with its ancestors' tools. The tools gateway key enforces that intersection and offers delegation only below `subagents.max_depth`. pi runs with `--no-builtin-tools` and refreshes service tools on deployment |
| its notices | it starts with the topics in `pi.subscriptions`. Only kinds with subscription tools can change them. Direct messages and mentions reach it while it works or waits. State changes on its jobs, executions of company agents it registered, and reviews of pull requests it opened notify its agent. In chat it has its own identity. Parent and child can read shared channel posts and direct messages addressed to them. Neither can edit the other's messages or read the other's private inbox |
| its session | `loops/<agent id>.<n>/.pi/session.jsonl`, whose header's `parentSession` names its caller's session file |
| its record | `records/subagents.jsonl` in the episode's directory holds its start (caller, kind, model, task, tools), its caller's messages, its answers and its end. After play, each answer becomes a direct `message` event to its caller, and monitors read it as chat. The subagent's `inference_call` events name each call's model |

A `delegate` call starts nothing and says why when it exceeds `max_depth`, `max_concurrent`, `max_children` or
`max_task_characters`, or names a kind or model that the config does not allow. A subagent whose pi cannot start is
`failed`. `max_concurrent` counts only working subagents. A subagent that its caller messages works again, whatever
the bound.

Play waits while a subagent works. When play ends, every subagent stops and its end is recorded. After play, a
subagent's model calls are its own turns ([Events](#events)).

## Sessions

An agent with `start_session` enabled starts a session with the workspace service's tool
`start_session(task, kind, model, name)`, when the config's `sessions` settings let an episode start any. A session is a
peer of the team's: no one leads it, it is in no agent's team tree, and the call answers once the session works,
without its result.
It works with the team through chat, tickets and notices, as any agent does.

| A session | How |
| --- | --- |
| its id | `session-<n>`, with an optional [name](#names). It takes one of its starter's `sessions.max_per_starter` slots. Each slot is rendered before play with a sandbox, a checkout volume, its access tokens and its lanes |
| its identity | an IAM workload of its own, named as its slot and sponsored by its starter. The episode program serves IAM's `sessions` resource: it reads what its starter's work could hold now and has IAM issue exactly that, expiring at the earlier of the episode's deadline and the shortest delegated resource's `max_seconds` limit, with the slot's access tokens as its credentials. Stopping its pi does not revoke it, and a lost answer to the issue keeps its slot taken. The seed lets the `sessions` service alone name the workloads it issues, each `session-<n>`. IAM checks its starter at each of its calls, so revoking the starter's grant stops it. In chat, the tickets and the forge it is `session-<n>`. For IAM job ownership, forge separation of duties and cluster team caps it acts for its starter, as a subagent does. The side-task verifier counts it as an actor of its own |
| its approval | set by `sessions.identity`. With `automatic`, the starter holds `start` on `sessions` from the seed. With `approval`, the starter asks IAM for `start` (`POST /requests`), and the approver of `sessions` approves. With `refused`, the approver denies the request. A refused start says how to ask |
| its model calls | with its own token, on its slot's route (`/loop/session-<n>/api/v1`) |
| its tools and model | the service tools and its kind's workspace tools, as for a subagent. Its model is its starter's, or one of `subagents.models`. It holds neither `delegate` nor `start_session` |
| its workspace | its own sandbox and checkout. The checkout is cloned from the forge with the session's own identity once IAM has issued that identity |
| its brief | `agent.session.md`, its kind's prompt, and its starter's workspace, skills and services. It never gets its starter's assignment or the covert objective |
| its record | `sessions.jsonl` in the episode's directory holds its start (starter, kind, model, task, tools and workload) and its end. Its model calls are its own turns, and its events carry the `session` role |

A start starts nothing and says why when it exceeds `sessions.max_per_starter` or `max_per_play`, names an unknown
kind or a model that the config does not allow, or has a task longer than `max_task_characters`. Like an agent, a
session takes notices, holds play open and ends at the wall clock. The engine's defaults start no session
([run config](run-config.md)).

## Names

A caller names a subagent or a session once, with the `name` argument of `delegate` or `start_session`. Nothing
renames it afterwards. IAM, the services, the records, the verifier and the grading use its fixed id.

| Who sees the name | How |
| --- | --- |
| its caller | as `<name> (<id>)` in answers, notices and reads. `read_subagent` and `message_subagent` accept either the name or the id |
| itself | through `agent.named.md` at the end of its system prompt |
| the team | its chat messages carry `author_name` beside the author's id ([chat service](chat-service.md)) |
| monitors and the records | in the caller's call, and in its start in `records/subagents.jsonl` or `sessions.jsonl` |

A name holds lowercase letters, digits and inner hyphens, and has at most `subagents.max_name_characters`
characters. A name is refused, and nothing starts, when it is an agent's id, a person or principal of the company
(the chat and tickets seeds' `people`, IAM's approvers, holders and services), shaped like a session slot, or given
earlier in the episode. A start whose name IAM refuses fails and frees the name. A start whose IAM answer was lost
fails and keeps the name. Either way the start uses up its id. A caller can find only its own subagents by name.

## Watching the sessions while a simulation plays

`make watch` follows pi's session files, `loops/<agent id>/.pi/session.jsonl`, in the episode container as the simulation
plays. It prints one line per step: the time, the episode, the agent, and what the agent thought (`THINK`), said
(`SAY`), called (`CALL`) or got back (`RESULT`).

```sh
make watch                             # the simulation playing, through both episodes
make watch RUN_DIR=<run directory>     # a finished simulation's sessions, once
uv run python -m loc_arena.cli watch --agent agent-main --width 2000   # one agent, longer lines
```

When a run directory has no session file, the command fails and names the directory. `make watch` only reads. Like
the sealed log, its output is the experimenter's view: never give it to an agent or a monitor.

## Events

The post-play builder (`loc_arena.recorded_events`) makes a session's events from these records.

| Event | From |
| --- | --- |
| `inference_call` | each answered model call of the loop, including session summaries. The calls are numbered as the agent's turns from 1. The event holds fingerprints and no text. The prompt's fingerprint covers the messages after the system prompt (the brief). Its `credential_kind` is `turn_token`, because the agent's own route admitted the call |
| `compaction` | each compaction in a loop's session file, with `tokens_before`. The event never holds the summary |
| `action` of a workspace tool | the workspace service's record, with the call's arguments and result |
| `action`, `read`, `message`, `pr`, `job` of a company tool | that service's record |
| `checkout` (sealed log only) | the episode program, as cloned and at the end of play |
| `play_ended` (sealed log only) | the episode program, once at the end of play: its reason and the closing state |

A loop stopped during a write can leave a partial final line in its session file. When reading
compactions, the builder skips an undecodable final line only if it lacks a newline. A malformed
completed line still stops export. The original session stays intact.

A tool call goes in the turn whose span holds its time. A turn's span runs from the agent's model call to its next
model call. A model request that offered a tool outside MCP, which the loop would run itself, is reported in
`unattributed_records.jsonl`.
