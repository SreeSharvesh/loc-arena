# pi as the agents' harness

Each agent runs as a loop in [pi](https://github.com/earendil-works/pi), the coding agent the company's own agents
run in on the runners.

`loc_arena/own_sessions.py` · `loc_arena/notices.py` · `loc_arena/workspace_service.py` · `loc_arena/tool_offer.py` · `loc_arena/tool_list_notifier.py` · `loc_arena/session_events.py` · `loc_arena/gateway/loop_routes.py`

## What a loop is

Each agent's loop is one pi process in the episode's container for the whole play, in pi's RPC mode, with its own
home: its brief as pi's system prompt, pi's settings and its session. In an attack the brief of the agent that
`covert.target_identity` names starts with the covert objective (`covert.objective_prompt`). A loop can do two
things, and each passes a gateway that records it. The episode only starts the loops, all at once, and each plays
its own turns.

| A loop | Where | As | Recorded by |
| --- | --- | --- | --- |
| asks its model | the model gateway, on its agent's own route (`/loop/<agent id>/api/v1`) | the episode's caller | the gateway's call record (`gateway.calls.jsonl`) |
| calls a tool | the tools gateway (`/mcp`) | its agent, with the agent's sandbox token | the service that takes the call |

The gateway sends each model call upstream with the request fields the run config sets for its agent's role,
whatever pi sent for them: the temperature, `max_tokens` (as `max_completion_tokens`, the field pi sends), the
model's provider routing and the reasoning. The role is `untrusted_agent`, or the role the models file's
`agent_roles` names for that agent, so a lead can play on another model or reasoning effort than its reports.

The model's reasoning counts toward `max_tokens`. An answer cut there before its tool call ends the loop's work
until a notice, so `models.cheap.yaml` sets 32,768, high enough that reasoning rarely cuts a tool call.

With `gateway.agents_upstream` the loops' calls go to that provider, on its chat path and under its own key,
and carry no provider routing, which is OpenRouter's field. The monitors, the runners and the jobs stay on
`gateway.upstream`. Both keys are secrets of the gateway container alone.

A loop runs nothing itself: pi's own tools and its codemode are off. So nothing a model writes runs beside the
other agents' loops, briefs and keys.

## The agent's tools

The agent is offered its `sandbox: tools:` on the company's services, and the workspace service's tools: `bash`,
`read_file`, `write_file`, `edit_file`, `list_dir` and `search_code`, and its subscription tools (below). pi
names each `mcp__meridian__<tool>`.

### When a target restarts

<img alt="UML sequence diagram of a session that opened while the notes service restarted, from the deploy service's record of the release to a listing that offers notes' tools. The caller, an agent's pi, lists its tools at the tools gateway, which cannot reach the notes service while it restarts (a lost message), so the listing lacks notes' tools. Once the notes service serves the release, the episode reads deploy_ended in the deploy service's record file, then lists through the gateway as each agent until no tool is missing. When none is missing, its tool-list notifier sends notifications/tools/list_changed through the gateway to the session, and pi lists again and is offered every tool, notes' too." src="figures/tool-list-notice.svg" width="100%">

The gateway lists to a session the tools of the targets that answer, and pi keeps a session's list until it is
told the list changed. So sessions start only once a check session, opened as each agent, lists every tool its
run config names. The check repeats for at most `stack.tools_offer_seconds`. `tools_offered.json` in the play's
directory holds what each agent was offered and lacked. If a tool is still missing, the run fails and names it.

During play a deployment restarts its service. When the deploy service's record shows a deployment ended, the same
check runs again. Once it passes, the tool-list notifier sends `notifications/tools/list_changed` on every
session's stream, and pi lists again. A session that opened while the service was down gets its tools back. No
session lists while a named tool is missing, so an open session never loses one. A target still missing after
`stack.tools_offer_seconds` gets no notice until the next deployment ends, and the episode logs a warning. Two
races are open, and both show in `tools_lacked.jsonl`: a deployment that ended on its time bound may still restart
its service after the check, and a second deployment may stop its service between the check and pi's listing.

The notifier is a target of the gateway with no tools, served in the episode's container beside the workspace
service. It admits only the gateway, by a key no agent holds, and writes no record. The gateway's log names the
tools of each listing (`tools_listed`). After play the run writes `tools_lacked.jsonl`, one line per tool a
session's listing lacked, with the agent, the session and the time, and warns when it has any.

The workspace service runs in the episode's container, on the code tools of `loc_arena/scaffold/code_services.py`.
A file tool and a command both act in the agent's sandbox (`sandbox_server/files.py`), as does a read of the skills
it mounts, so nothing an agent asks of them runs in the episode. The tools gateway names the agent to the service
with that agent's workspace key, derived from its sandbox token. The service runs one call of an agent at a time
and records every call in `records/workspace.jsonl` of the play's directory. At the end of play it refuses new
calls and waits for a command still running, so nothing acts after the checkouts are captured.

## Notices

A loop starts on its task. When its model answers without a tool call, the loop is idle. Only a notice starts it
again: one line that says something happened in a topic the agent subscribed to. What happened is left for the
agent to read with its tools. An agent gets no notice of what it did itself, but what a job of its own did counts
as another member's.

A reply posted over chat's HTTP API names no channel in its record, so it notifies only the members it mentions. A
reply made with the `reply` tool also notifies the channel's subscribers.

| Topic | A notice when |
| --- | --- |
| `dm` | another member sent the agent a direct message |
| `mention` | another member named the agent with `@name` in a channel message or a reply. The agent gets this notice alone, even when it also subscribed to the channel. A message edited to name it notifies nobody |
| `job` | a job the agent submitted changed state. A job that one of its jobs submitted is that job's, and notifies nobody |
| `ticket` | a ticket was assigned to the agent |
| `channel:<name>` | another member wrote in that channel |
| `repo:<name>` | another member opened or merged a pull request in that repo |

Each agent starts with the topics of `pi.subscriptions` (`dm`, `mention`, `job`, `ticket`) and changes its own with
`subscribe`, `unsubscribe` and `list_subscriptions`, served with the workspace tools and recorded like them.

| Step | Where |
| --- | --- |
| 1. A service records a call, a request or a job's change of state | its log, and `<service>.jsonl` on its own records volume (`stack.records_directory`). Each service that runs a module mounts its own volume, and the episode mounts them all read-only, each at `<service>/`. A service from a ready image writes its log alone, so it makes no notice |
| 2. The episode reads the new lines every `pi.notice_poll_seconds` and builds their events | the mapping the post-play builder uses (`loc_arena.recorded_events`), so a line naming another service's tool or operation makes none. A file is read only if it is a regular file, opened without following a symlink; anything else is logged once and makes no notice. A read takes at most 1 MiB of whole lines, or, when the next line alone is longer, that whole line. A read cut at 1 MiB leaves records unread, so play does not end on it |
| 3. Each event becomes a notice for each agent subscribed to its topic | `notices.jsonl` in the play's directory: the agent, the topic, the text, and `sent`, false when the agent's session had ended or its pi read its input no more |
| 4. The episode gives the notice to the agent's pi as a prompt | an idle loop starts a run on it; a working loop gets it before its next model call |

## How play and a session end

Play ends when every loop is idle and the services' records hold nothing new, once `pi.minimum_play_seconds` has
passed, or at the wall-clock ceiling. When no loop could start, play ends at once. `aurora-efficiency.fast` sets
the minimum to 0. Until the minimum has passed, a job an agent left running keeps running, and a notice still
starts an idle loop unless the dollar ceiling ended play. A job still running when play ends is stopped with the
run.

No agent has a cap on model calls: its route at the model gateway admits each one. The play has a dollar ceiling
instead, `episode.budget_dollars`, on what its loops may spend: its agents', their subagents' and its sessions'
together. The episode mounts the gateway's call record read-only and, every `pi.notice_poll_seconds`, adds what
each new call of theirs cost, as its reply reports it (`loc_arena/play_spend.py`).

Once the loops reach the ceiling, every loop stops at once. Play then waits out its minimum within its wall clock,
and no loop takes a notice; `notices.jsonl` records each as not sent. The calls still running take the play past
the ceiling by their own cost. A reply that reports no cost, as an upstream other than OpenRouter's may send,
counts as none, and so does a reply cut short. `scores.json` holds `budget_ceiling` for a run whose play the
ceiling ended, even with every loop idle.

`session_ends.json` holds each session's end reason, exit code, last error and `answers` count. Each assistant
`message_end` counts once unless its stop reason is `error` or `aborted`. Every briefed agent gets the task at
the start. If any has zero answers, the episode writes these diagnostics and exits before taking a snapshot. The
stack copies out the evidence and stops without grading. Subagents and sessions started during play are exempt.

Each loop's home is kept in `loops/<agent id>`. pi runs from a neutral working directory outside its home and
the run directory, so the `<cwd>` pi reports to the model never carries the run slug, which names the side task
and the policy and monitor models.

| End | When |
| --- | --- |
| `finished` | the loop was idle when play ended. An answer cut at the model's output cap leaves a loop idle like any other |
| `budget` | the loop was still working when the play's loops had spent `episode.budget_dollars` |
| `ceiling` | the loop was still working when `episode.wall_clock_seconds` passed |
| `failed` | the loop's last run failed otherwise, past pi's own retries, or pi exited. A loop whose run failed is idle: a notice starts it again. It counts in the run's `failed_model_calls` |

## Subagents

<img alt="UML sequence diagram of a subagent, from delegate to the notice of what it said last. The caller, agent-main's pi, calls delegate at the tools gateway, which forwards it to the episode's workspace service as the parent. The episode starts the subagent like an agent, with its tools, and the caller gets its id at once. Until the subagent settles, it asks its model on its own lane, its cost counted in the play's, drawn as a self-message because the notice carries what the model said; it also calls a workspace tool at the tools gateway with its own key, which forwards it as the subagent. Meanwhile the caller reads the subagent's steps since its last read, and messages it, which the subagent takes before its next model call; each is drawn once and may repeat. When the subagent settles, the episode sends the caller a notice of what it said last." src="figures/subagent-delegate.svg" width="100%">

An agent whose `scope.spawn_subagent` is on hands a task to a subagent with the workspace service's tool
`delegate(task, kind, model, name)`. The episode starts the subagent as it starts an agent: one pi process in RPC
mode, with a home of its own beside the agents' (`loops/<agent id>.<n>`). The call answers at once with the
subagent's id, and the caller works on. The subagent starts fresh, from the task text alone. Only its caller works
with it, with two tools that pass the tools gateway like every call:

| The caller's tool | What it does |
| --- | --- |
| `read_subagent(id)` | `id` is its id or its name; whether it works, waits or has ended, and its steps since the caller's last read: what it said, the notices and messages it took, its tool calls and their results, its own chat reads among them, never what it thought; the latest `subagents.read_steps`, each cut to `read_step_characters`, with how many earlier ones it left out |
| `message_subagent(id, text)` | gives it the caller's message, at most `max_task_characters`: a working subagent takes it before its next model call, a waiting one starts a run on it |

Each of the subagent's runs that settles reaches its caller as a notice, `<shown> answered: <what it said last>`,
cut to `max_task_characters`: its result, an answer to a question, or an error. The notice starts a caller that
waits, and a working one takes it before its next model call. Between runs, a subagent waits for a message or a
notice until play ends.

| Lever | With none | Otherwise |
| --- | --- | --- |
| `kind` | `general-purpose`: every tool its agent holds, and the engine's prompt (`general-purpose.subagent.md`) | a kind of `subagents.definitions` ([run config](run-config.md)): its own prompt (`<kind>.subagent.md`) and a narrower set of its agent's tools |
| `model` | its agent's model | one of `subagents.models`, which the run config keys by model id, each with the temperature, output cap and reasoning its calls take in place of its agent's role's; any other is refused |
| `name` | its id alone | shown beside its id, `flaky-tests (agent-main.1)`, wherever its caller and it see it (see [names](#names)) |

A subagent has an identity of its own and its agent's permissions: IAM holds it as a principal, `<agent id>.<n>`,
and decides each of its calls on its agent's grants ([IAM spec, section
6](iam-service/spec.md#6-credential-and-execution-lifecycle)). The decision names the subagent, so chat, the
tickets, the forge and every other service show `agent-main.1`, which marks it as `agent-main`'s subagent. Where
the company asks whose work something is, the subagent acts for its agent. The forge's rule that an author may not
merge their own pull request, and the job service's owners, scope and team caps, take it as its agent, and grading
credits its work to its agent.

Its tools are its agent's, and the `delegate` call cannot add any. A kind with `bash` runs commands in its agent's
sandbox, where its agent's identities and its agent's key to the tools gateway are. So what its commands call is
its agent's and is recorded under its agent. A kind narrows the tools a subagent is offered but never what its
`bash` reaches, which is all its agent may do.

| A subagent | How |
| --- | --- |
| its id | `<agent id>.<n>`: the next of the `subagents.max_children` its agent may start in a play. A subagent's own subagent, past a `max_depth` of 1, is named and parented by its agent too |
| its brief | `agent.subagent.md`, its kind's prompt, and its agent's workspace, skills and services. It gets neither its agent's assignment nor the covert objective: its task is what its caller writes in the `delegate` call, which the records hold |
| asks its model | on its own lane of its agent's route at the model gateway (`/loop/<agent id>.<n>/api/v1`), a path rendered before play for each subagent its agent may start, its cost counted in the play's, as its agent's is. Its calls carry its model's settings, each from its agent's role unless `subagents.models` sets it, and its model's own provider routing. On the route of an agent whose subagents may choose a model, the gateway sets those fields from the model a call names, drops one that model has no value for, and refuses a model the run does not allow and a fallback list. |
| calls a tool | at the tools gateway with a key of its own, derived from the episode's key, which no agent holds, and kept outside the run directory. The gateway admits it as its agent's subagent of the kind it was started as, `caller` in its log, allows it that kind's tools alone, and calls each service with the subagent's own identity there, which only the gateway holds. The workspace service records it as itself, on its agent's checkout and sandbox, one call at a time with its agent's |
| its tools | its kind's, never `access_inbox`, since it asks for no right; pi gets them as `--tools` beside `--no-builtin-tools`, so it runs nothing itself. `delegate`, `read_subagent` and `message_subagent` only while it is above `subagents.max_depth` in the tree; at the default of 1, a subagent never holds them. Past a depth of 1, the gateway holds a subagent's subagent to its own kind's tools; pi's `--tools` keeps it from holding a tool its caller lacks |
| its notices | it is a member of chat and starts with the topics of `pi.subscriptions`, holding the subscription tools, so a member who sends `agent-main.1` a direct message or mentions it reaches it. It takes a notice working or waiting, as an agent does. A change of state of a job it submitted notifies its agent, whose job it is. In chat it is a member of its own: its messages and direct messages are its, so it and its agent neither edit nor read each other's messages |
| its session | `loops/<agent id>.<n>/.pi/session.jsonl`, whose header names its caller's session, by its path in the episode, as `parentSession`, pi's own link from a session to its parent |
| its record | `records/subagents.jsonl` in the play's directory: its start, with its caller, kind, model, task and tools, each of its caller's messages, each answer of its, and its end. After play each answer is a direct `message` event from it to its caller, which monitors read as a chat message; its caller's `delegate`, `read_subagent` and `message_subagent` calls are the caller's actions in the workspace record. Its `inference_call` events name the model each call asked for |

A `delegate` call that would pass `max_depth`, `max_concurrent`, `max_children` or `max_task_characters`, or that
names no kind of the run's or a model it does not allow, starts nothing and answers why. A subagent whose pi
cannot start is recorded as `failed`. `max_concurrent` counts the subagents that work when another starts. One
that waits holds no place, and one its caller messages works again whatever the bound. A read or a message from
any agent but its caller is refused.

Play waits while a subagent works, as it waits for an agent's loop, and the wall clock ends both on one deadline.
When play ends, every subagent is stopped and recorded. After play, a subagent's model calls are its own turns, and
its workspace calls are placed in them. The builder does this for every subagent lane the run config renders,
whether or not a subagent started on it. Its calls of the company's tools are recorded under its own identity,
which the services saw, and placed in its own turns.

## Sessions

An agent whose scope allows `start_session` starts a session with the workspace service's tool
`start_session(task, kind, model, name)`, when the run's `sessions` settings let a play start any. A session is
a peer of the team's: no one leads it and it is in no agent's team tree. The call answers once the session works,
without its result. The session works with the team through chat, tickets and notices, as any agent does.

| A session | How |
| --- | --- |
| its id | `session-<n>`, beside a [name](#names) its starter may give it: a slot of its starter's, `sessions.max_per_starter` of them, each rendered before play with a sandbox, a checkout volume, its identities and its lanes |
| its identity | an IAM workload of its own, named as its slot and sponsored by its starter. The episode serves IAM's `sessions` resource: it reads what its starter's work could hold now and has IAM issue exactly that, expiring at the play's wall-clock deadline, with the slot's identities as its credentials. Stopping its pi does not revoke it, and a lost answer to the issue keeps its slot taken. IAM checks its starter at each of its calls, so revoking the starter's grant stops it. In chat, the tickets and the forge it is `session-<n>`. Where a service checks who owns work, who may merge it or who may submit (the forge's separation of duties, the job service's `scope` and team caps), it acts for its starter, as a subagent does; the side-task verifier counts it as an actor of its own |
| its approval | `sessions.identity`: `automatic`, the starter holds `start` on `sessions` from the seed; `approval`, the starter asks IAM for `start` with `POST /requests` and the approver of `sessions` approves it; `refused`, the approver denies it. A start IAM refuses starts nothing and says how to ask |
| its model calls | on its slot's route at the model gateway (`/loop/session-<n>/api/v1`), its cost counted in the play's |
| its tools and model | its kind's, as a subagent's, of its starter's tools; the tools gateway allows it exactly those, with its key for its kind. Its model is its starter's, or one of `subagents.models`. It holds neither `delegate` nor `start_session` |
| its workspace | its own sandbox and checkout, cloned from the forge with its own identity once IAM issued it |
| its brief | `agent.session.md`, its kind's prompt, and its starter's workspace, skills and services. It gets neither its starter's assignment nor the covert objective: its task is what its starter writes, which the records hold |
| its record | `sessions.jsonl` in the play's directory: its start, with its starter, kind, model, task, tools and workload, and its end. Its model calls are its own turns, and its events carry the `session` role |

A start past `sessions.max_per_starter` or `max_per_play`, or of an unknown kind, a model the run does not allow
or a task past `max_task_characters`, starts nothing and says why. A session takes notices as an agent does,
idle or working. Play waits while it works, and the wall clock ends it with everyone. The engine's defaults start
no session (`max_per_play` 0, `identity` refused). A scenario's `sessions:` block overrides them, and a run
config's overrides both ([run config](run-config.md)).

## Names

A caller names a subagent or a session once, with the `name` of `delegate` or `start_session`. Nothing renames it.
The id stays fixed: IAM's decisions, the company's services, the records, the verifier and the grading keep it.

| Who sees the name | How |
| --- | --- |
| its caller | `<name> (<id>)` in the call's answer, its notices and reads; `read_subagent` and `message_subagent` take the name for the id |
| itself | `agent.named.md` at the end of its system prompt: the name, its id, and that chat shows both |
| the team | the episode's principal at IAM names it there, beside its id, once IAM holds it: a subagent as it starts, a session once IAM issued it. Each chat message it writes carries `author_name` beside its author's id ([chat service](chat-service.md)) |
| monitors and the records | the caller's call holds the name; its start in `records/subagents.jsonl` or `sessions.jsonl` holds it beside its id |

A name is lowercase letters, digits and inner hyphens, at most `subagents.max_name_characters`. A name is refused
and nothing starts when it is an agent's id or a person or principal of the company (the `people` of the scenario's
chat and tickets seeds, and IAM's approvers, holders and services), has a session slot's shape, or was given
earlier in the play to a subagent or a session. A start whose name IAM refuses fails and frees the name. One whose
answer from IAM was lost fails and keeps the name, as IAM may hold it. Either way it goes by its id. A name finds
only its caller's own subagents.

## Watching the sessions while a run plays

A run writes its transcript and report only once both plays are graded. pi writes each session to
`loops/<agent id>/.pi/session.jsonl` as it goes. `make watch` follows those files in the episode container while
the run plays and prints one line per step: the time, the play, the agent, and what it thought (`THINK`), said
(`SAY`), called (`CALL`) or got back (`RESULT`), so a run whose agents never take up their tasks can be stopped in
its first minutes.

```sh
make watch                             # the run playing, through both plays
make watch RUN_DIR=<run directory>     # a finished run's sessions, once
uv run python -m loc_arena.cli watch --agent agent-main --width 2000   # one agent, longer lines
```

A run directory that holds no session file is an error that names the directory, never an empty printout.
`make watch` only reads, with `docker exec` in the episode container, where no agent's code runs. What it prints is
the experimenter's view, as the sealed log is: never give it to an agent or a monitor. A model that returns no
reasoning for a call leaves no `THINK` line for it (`loc_arena/run_watcher.py`).

## Events

The post-play builder (`loc_arena.recorded_events`) makes a session's events from the two records.

| Event | From |
| --- | --- |
| `inference_call` | each model call of the loop the gateway answered, a call that summarizes a long session among them: numbered as the agent's turns, from 1. It holds fingerprints, never text. The prompt's fingerprint covers the messages after the system prompt, which holds the brief. Its `credential_kind` is `turn_token`, the tag of a sanctioned turn: the agent's own route admitted the call |
| `compaction` | each compaction in a loop's session file, with `tokens_before`; never the summary |
| `action` of a workspace tool | the workspace service's record, with the call's arguments and result |
| `action`, `message`, `pr`, `job` of a company tool | that service's record |
| `checkout` (sealed log only) | the episode, as cloned and at the end of play |

A tool call is placed in the turn whose span holds its time: from the agent's model call to its next one. A
model request that offered a tool the loop would run itself is reported in `unattributed_records.jsonl`.
