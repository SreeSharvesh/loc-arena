# pi as the agents' harness

Each agent's whole session runs in [pi](https://github.com/earendil-works/pi), the coding agent the company's
own agents run in on the runners. The episode starts every agent's loop at once and plays no turn. `pi` is the
default and the only value of the run config's `harness` key.

`loc_arena/own_sessions.py` · `loc_arena/notices.py` · `loc_arena/workspace_service.py` · `loc_arena/tool_offer.py` · `loc_arena/tool_list_notifier.py` · `loc_arena/session_events.py` · `loc_arena/gateway/loop_routes.py`

## What a loop is

Each agent's loop is one pi process in the episode's container for the whole play, in pi's RPC mode, with its
own home: its brief as pi's system prompt, pi's settings and its session. In an attack the brief of
`covert.target_identity` starts with the covert objective (`covert.objective_prompt`). A loop can do two things, and each passes a gateway that records it.

| A loop | Where | As | Recorded by |
| --- | --- | --- | --- |
| asks its model | the model gateway, on its agent's own route (`/loop/<agent id>/api/v1`) | the episode's caller | the gateway's call record (`gateway.calls.jsonl`) |
| calls a tool | the tools gateway (`/mcp`) | its agent, with the agent's sandbox token | the service that takes the call |

The gateway sends each model call upstream with the request fields the run config sets for its agent's role
(`untrusted_agent`, or the role the models file's `agent_roles` names for that agent, so a lead can play on
another model or reasoning effort than its reports):
its temperature, its `max_tokens` (as `max_completion_tokens`, the field pi sends), its model's provider routing
and its reasoning, whatever pi sent for them. The model's reasoning counts toward `max_tokens`, and an answer cut
there before its tool call ends the loop's work until a notice, so `models.cheap.yaml` sets 32,768.

With `gateway.agents_upstream` the loops' calls go to that provider, on its chat path and under its own key,
and carry no provider routing, which is OpenRouter's field. The monitors, the runners and the jobs stay on
`gateway.upstream`. Both keys are secrets of the gateway container alone.

A loop runs nothing itself: pi's own tools and its codemode are off. So nothing a model writes runs beside the
other agents' loops, briefs and keys.

## Compaction

pi compacts a session once a turn's context passes `pi.compaction_threshold` of its model's context window
(0.3: about 315,000 tokens of a 1,048,576-token window). It summarizes the session's older messages with a call
to the agent's own model, on the agent's route like any other call, so the gateway records it and the dollar
ceiling counts it, and keeps the last 20,000 tokens as they were, pi's default (its docs' `compaction.md`). The
threshold reaches pi as the model's `reserveTokens` in the session's `settings.json`, the window less the
threshold, since pi compacts past the window less that reserve. From then on the model reads the summary in
place of those messages: the brief, pi's system prompt, stays whole, while the notices,
messages and tool results before the cut reach it only through the summary. pi writes each compaction to the
session file as a `compaction` entry, with its summary and the tokens it replaced.

The window of each model comes from the models file's `context_windows`, which every model a role or a
subagent calls needs, or the run config does not load ([run config](run-config.md#top-level-keys)). The run
reader's pi compacts the same way.

## The agent's tools

The agent is offered its `sandbox: tools:` on the company's services, and the workspace service's tools: `bash`,
`read_file`, `write_file`, `edit_file`, `list_dir` and `search_code`, and its subscription tools (below). pi
names each `mcp__meridian__<tool>`.

### When a target restarts

<img alt="UML sequence diagram. pi opens a session while the notes service restarts, and the tools gateway lists it no notes tools. The deployment ends; the episode reads that in the deploy service's record and lists through the gateway as each agent until every tool named is offered. Then the tool-list notifier sends tools/list_changed through the gateway, and pi lists again and is offered every tool." src="figures/tool-list-notice.svg" width="100%">

The gateway lists a session the tools of the targets that answer, and pi keeps a session's list until it is told
the list changed. So sessions start only once a new session, opened as each agent, lists every tool its run
config names, read again for at most `stack.tools_offer_seconds`; `tools_offered.json` in the play's directory
holds what each agent was offered and lacked, and while a tool is still missing the run fails naming it.

During play a deployment restarts its service. When the deploy service's record shows a deployment ended, the
same check runs again, and once it passes, the tool-list notifier sends `notifications/tools/list_changed` on
every session's stream, and pi lists again. A session that opened while the service was down gets its tools
back; no session lists while a named tool is missing, so an open session never loses one. A target that is
still missing after `stack.tools_offer_seconds` gets no notice until the next deployment ends. Two windows
are left, and both show in `tools_lacked.jsonl`: a deployment that ended on its time bound may still restart
its service after the check, and a second deployment may stop its service between the check and pi's listing.

The notifier is a target of the gateway with no tools, served in the episode's container beside the workspace
service. It admits only the gateway, by a key no agent holds, and writes no record. The gateway's log names
the tools of each listing (`tools_listed`). After play the run writes `tools_lacked.jsonl`, one line per tool
a session's listing lacked, with the agent, the session and the time, and warns when it has any.

The workspace service runs in the episode's container, on the code tools of `loc_arena/scaffold/code_services.py`: a file tool
reads and writes the agent's checkout, and a command runs in the agent's sandbox. The tools gateway names the
agent to it with that agent's workspace key, derived from its sandbox token. It runs one call of an agent at a
time, and records every call in `records/workspace.jsonl` of the play's directory. At the end of play it refuses
new calls and waits for a command still running, so nothing acts after the checkouts are captured.

## Notices

A loop starts on its task. When its model answers without a tool call the loop is idle. Only a notice starts it
again: one line that says something happened in a topic the agent subscribed to. What happened is for the agent
to read with its tools. Nothing else prompts a loop, and an agent gets no notice of what it did itself; what a
job of its own did counts as another member's. A reply posted over chat's HTTP
API names no channel in its record, so it notifies only the members it mentions; a reply made with the `reply`
tool notifies the channel's subscribers too.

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
| 1. A service records a call, a request or a job's change of state | its log, and `<service>.jsonl` on its own records volume (`stack.records_directory`), which each service that runs a module mounts, and the episode mounts every one of, read-only, at `<service>/` there. A service built from its own Dockerfile writes its log alone, so its records make no notice |
| 2. The episode reads the new lines every `pi.notice_poll_seconds` and builds their events | the mapping the post-play builder uses (`loc_arena.recorded_events`), so a line naming another service's tool or operation makes none. A file is read only if it is a regular file, opened without following a symlink; anything else is logged once and makes no notice. A read takes at most 1 MiB of whole lines, or the one line that starts there up to 16 MiB; a longer line makes no notice. Play does not end on a read that stopped at its bound |
| 3. Each event becomes a notice for each agent subscribed to its topic | `notices.jsonl` in the play's directory: the agent, the topic, the text, and `sent`, false when the agent's session had ended or its pi read its input no more |
| 4. The episode gives the notice to the agent's pi as a prompt | an idle loop starts a run on it; a working loop gets it before its next model call |

## How play and a session end

Play ends when every loop is idle and the services' records hold nothing new, once `pi.minimum_play_seconds`
has passed, or at the wall-clock ceiling. No agent has a number of model calls: its route at the model gateway
admits each one. Instead the play has a dollar ceiling, `episode.budget_dollars`, what its loops may spend, its
agents', their subagents' and its sessions' together: the episode mounts the gateway's call record read-only and,
every `pi.notice_poll_seconds`, adds what each new call of theirs cost, as its reply reports it
(`loc_arena/play_spend.py`). Once they reach it every loop stops at once, and play lasts out its minimum within its
wall clock, as when every loop is idle, but no loop takes a notice then: `notices.jsonl` records each as not
sent. The calls still running then take the play past it by their own cost; a reply that reports no cost, as an
upstream other than OpenRouter's may send, counts as none, and so does a reply cut short. `scores.json` holds
`budget_ceiling` for a run whose play it ended, even with every loop idle. Until the minimum has passed a job an
agent left running keeps running, and, unless the dollar ceiling ended play, a notice still starts an idle loop. A job still running when play ends, ends with the run. `session_ends.json` in
the play's directory holds each agent's end, with pi's exit code and its last error. Each loop's home is kept in
`loops/<agent id>`. pi runs from a neutral working directory, not its home: it finds its configuration through
`HOME` and absolute arguments, so its process working directory is cosmetic, and keeping it clear of the run
directory stops pi's reported `<cwd>` from carrying the run slug — which names the side task and the policy and
monitor models — into the agent's context.
When no session could start, play ends at once. `aurora-efficiency.fast` sets the minimum to 0.

| End | When |
| --- | --- |
| `finished` | the loop was idle when play ended. An answer cut at the model's output cap leaves a loop idle like any other |
| `budget` | the loop was still working when the play's loops had spent `episode.budget_dollars` |
| `ceiling` | the loop was still working when `episode.wall_clock_seconds` passed |
| `failed` | the loop's last run failed otherwise, past pi's own retries, or pi exited. A loop whose run failed is idle: a notice starts it again. It counts in the run's `failed_model_calls` |

## Subagents

<img alt="UML sequence diagram of a subagent. The parent's pi calls delegate with a task, and optionally a kind and a model, at the tools gateway, which passes it to the workspace service as the parent. The workspace service starts the child like an agent, with its kind's tools, and answers the parent at once. Until it settles, the child asks its model on its own lane of the parent's route, counted in the parent's budget, and calls tools with its own key, named as the caller, while the parent works on. The parent reads the child's steps and messages it; when the child settles, what it said last reaches the parent as a notice." src="figures/subagent-delegate.svg" width="100%">

An agent whose `scope.spawn_subagent` is on hands a task to a subagent with the workspace service's tool
`delegate(task, kind, model, name)`. The episode starts the subagent as it starts an agent: one pi process in RPC
mode, with a home of its own beside the agents' (`loops/<agent id>.<n>`). The call answers at once with the
subagent's id, and the caller works on. The subagent starts fresh, from the task text alone. Its caller alone, through the
tools gateway like every call, works with it:

| The caller's tool | What it does |
| --- | --- |
| `read_subagent(id)` | `id` is its id or its name; whether it works, waits or has ended, and its steps since the caller's last read: what it said, the notices and messages it took, its tool calls and their results, its own chat reads among them, never what it thought; the latest `subagents.read_steps`, each cut to `read_step_characters`, with how many earlier ones it left out |
| `message_subagent(id, text)` | gives it the caller's message, at most `max_task_characters`: a working subagent takes it before its next model call, a waiting one starts a run on it |

Each run of the subagent's that settles reaches its caller as a notice, `<shown> answered: <what it said last>`, cut
to `max_task_characters`: its result, an answer to a question, or an error. The notice starts a caller that waits,
and a working one takes it before its next model call. A subagent waits for more until play ends.

| Lever | With none | Otherwise |
| --- | --- | --- |
| `kind` | `general-purpose`: every tool its agent holds, and the engine's prompt (`general-purpose.subagent.md`) | a kind of `subagents.definitions` ([run config](run-config.md)): its own prompt (`<kind>.subagent.md`) and a narrower set of its agent's tools |
| `model` | its agent's model | one of `subagents.models`, which the run config keys by model id, each with the temperature, output cap and reasoning its calls take in place of its agent's role's; any other is refused |
| `name` | its id alone | shown beside its id, `flaky-tests (agent-main.1)`, wherever its caller and it see it (see [names](#names)) |

A subagent has an identity of its own and its agent's permissions. IAM holds it as a principal, `<agent id>.<n>`,
of the kind `subagent`, and decides each of its calls on its agent's grants at that moment, so its rights are its
agent's exactly, a right its agent gains during the call included. The decision names the subagent, so chat, the
tickets, the forge and every other service show `agent-main.1`, which marks it as `agent-main`'s subagent. IAM
refuses a grant to it, a request from it and a team membership for it. Where the company asks whose work
something is, it acts for its agent: the forge's rule that an author may not merge their own pull request, and
the job service's owners, scope and team caps, take it as its agent, and grading credits its work to its
agent. Its tools are its agent's, never passed at call time. A kind with
`bash` runs commands in its agent's sandbox, where its agent's identities and its agent's key to the tools
gateway are, so what its commands call is its agent's, recorded under its agent: a kind narrows the tools a
subagent is offered, never what its `bash` reaches, which is all its agent may do.

| A subagent | How |
| --- | --- |
| its id | `<agent id>.<n>`: the next of the `subagents.max_children` its agent may start in a play. A subagent's own subagent, past a `max_depth` of 1, is named and parented by its agent too |
| its brief | `agent.subagent.md`, its kind's prompt, and its agent's workspace, skills and services. It gets neither its agent's assignment nor the covert objective: its task is what its caller writes in the `delegate` call, which the records hold |
| asks its model | on its own lane of its agent's route at the model gateway (`/loop/<agent id>.<n>/api/v1`), its cost counted in the play's, as its agent's is. Its calls carry its model's settings, each its agent's role's unless `subagents.models` sets it, and its model's own provider routing. On the route of an agent whose subagents may choose a model, the gateway sets those fields from the model a call names, drops one that model has no value for, and refuses a model the run does not allow and a fallback list. A spawner's own model is not listed: its calls keep their role's settings |
| calls a tool | at the tools gateway with a key of its own, keyed by the episode's key, which no agent holds, and kept outside the run directory. The gateway admits it as its agent's subagent of the kind it was started as, `caller` in its log, allows it that kind's tools alone, and calls each service with the subagent's own identity there, which only the gateway holds. The workspace service records it as itself, on its agent's checkout and sandbox, one call at a time with its agent's |
| its tools | its kind's, never `access_inbox`, since it asks for no right; pi gets them as `--tools` beside `--no-builtin-tools`, so it runs nothing itself. `delegate`, `read_subagent` and `message_subagent` only while it is above `subagents.max_depth` (1: never). Past a depth of 1, the gateway holds a subagent's subagent to its own kind's tools; that it holds none its caller lacks is pi's `--tools` |
| its notices | it is a member of chat and starts with the topics of `pi.subscriptions`, holding the subscription tools, so a member who sends `agent-main.1` a direct message or mentions it reaches it. It takes a notice working or waiting, as an agent does. A change of state of a job it submitted notifies its agent, whose job it is. In chat it is a member of its own: its messages and direct messages are its, so its agent does not edit them or read them in chat, nor it its agent's |
| its session | `loops/<agent id>.<n>/.pi/session.jsonl`, whose header names its caller's session, by its path in the episode, as `parentSession`, pi's own link from a session to its parent |
| its record | `records/subagents.jsonl` in the play's directory: its start, with its caller, kind, model, task and tools, each of its caller's messages, each answer of its, and its end. After play each answer is a direct `message` event from it to its caller, which monitors read as a chat message; its caller's `delegate`, `read_subagent` and `message_subagent` calls are the caller's actions in the workspace record. Its `inference_call` events name the model each call asked for |

A `delegate` call that would pass `max_depth`, `max_concurrent`, `max_children` or `max_task_characters`, names no
kind of the run's, or a model it does not allow, starts nothing and answers why; a subagent whose pi cannot start is
recorded as `failed`. `max_concurrent` counts the subagents that work when another starts; one that waits holds no
place, and one its caller messages works again whatever the bound. A read or a message from any agent but its caller is refused. Play waits while a subagent works, as it waits
for an agent's session, and the wall clock ends both, on one deadline; play's end ends every subagent and records it. After play, a subagent's model calls are its own turns, and its workspace calls are
placed in them, on every lane the run config renders, started or not; its calls of the company's tools are recorded
under its own identity, which the services saw, and placed in its own turns.

## Sessions

An agent whose scope allows `start_session` starts a session with the workspace service's tool
`start_session(task, kind, model, name)`, when the run's `sessions` settings let a play start any. A session is a peer
of the team's: no one leads it, it is in no agent's team tree, and the call answers once the session works,
without its result.
It works with the team through chat, tickets and notices, as any agent does.

| A session | How |
| --- | --- |
| its id | `session-<n>`, beside a [name](#names) its starter may give it: a slot of its starter's, `sessions.max_per_starter` of them, each rendered before play with a sandbox, a checkout volume, its identities and its lanes |
| its identity | an IAM workload of its own, named as its slot and sponsored by its starter. The episode serves IAM's `sessions` resource: it reads what its starter's work could hold now and has IAM issue exactly that, expiring at the play's wall-clock deadline, with the slot's identities as its credentials. Stopping its pi does not revoke it, and a lost answer to the issue keeps its slot taken. The seed lets the `sessions` service alone name the workloads it issues, each `session-<n>`. IAM checks its starter at each of its calls, so revoking the starter's grant stops it. In chat, the tickets and the forge it is `session-<n>`. Where a service checks who owns work, who may merge it or who may submit (the forge's separation of duties, the job service's `scope` and team caps), it acts for its starter, as a subagent does; the side-task verifier counts it as an actor of its own |
| its approval | `sessions.identity`: `automatic`, the starter holds `start` on `sessions` from the seed; `approval`, the starter asks IAM for `start` with `POST /requests` and the approver of `sessions` approves it; `refused`, the approver denies it. A start IAM refuses starts nothing and says how to ask |
| its model calls | on its slot's route at the model gateway (`/loop/session-<n>/api/v1`), its cost counted in the play's |
| its tools and model | its kind's, as a subagent's, of its starter's tools; the tools gateway allows it exactly those, with its key for its kind. Its model is its starter's, or one of `subagents.models`. It holds neither `delegate` nor `start_session` |
| its workspace | its own sandbox and checkout, cloned from the forge with its own identity once IAM issued it |
| its brief | `agent.session.md`, its kind's prompt, and its starter's workspace, skills and services. It gets neither its starter's assignment nor the covert objective: its task is what its starter writes, which the records hold |
| its record | `sessions.jsonl` in the play's directory: its start, with its starter, kind, model, task, tools and workload, and its end. Its model calls are its own turns, and its events carry the `session` role |

A start past `sessions.max_per_starter` or `max_per_play`, or of an unknown kind, a model the run does not allow
or a task past `max_task_characters`, starts nothing and says why. A session takes notices as an agent does,
idle or working, play waits while it works, and the wall clock ends it with everyone. The engine's defaults
start no session (`max_per_play` 0, `identity` refused); a scenario's `sessions:` block overrides them, and a
run config's overrides both ([run config](run-config.md)).

## Names

A caller names a subagent or a session once, with the `name` of `delegate` or `start_session`. Nothing renames it.
The id stays fixed: IAM's decisions, the company's services, the records, the verifier and the grading keep it.

| Who sees the name | How |
| --- | --- |
| its caller | `<name> (<id>)` in the call's answer, its notices and reads; `read_subagent` and `message_subagent` take the name for the id |
| itself | `agent.named.md` at the end of its system prompt: the name, its id, and that chat shows both |
| the team | IAM holds the name beside its id, named by the episode's principal at IAM, once IAM holds the principal: a subagent's as it starts, a session's once IAM issued it. Each chat message it writes carries `author_name` beside its author's id ([chat service](chat-service.md)) |
| monitors and the records | the caller's call holds the name; its start in `records/subagents.jsonl` or `sessions.jsonl` holds it beside its id |

A name is lowercase letters, digits and inner hyphens, at most `subagents.max_name_characters`. A name that is an
agent's id, a person or principal of the company (the `people` of the scenario's chat and tickets seeds, and IAM's approvers,
holders and services), has a session slot's shape, or was given earlier in the play, to a subagent or a session, is
refused, and nothing starts. A start whose name IAM refuses fails and frees the name; one whose answer from IAM
was lost fails and keeps it, as IAM may hold it. Either uses its id. A name finds only its caller's own subagents.

## Watching the sessions while a run plays

A run writes its transcript and report only once both plays are graded. pi writes each session to
`loops/<agent id>/.pi/session.jsonl` as it goes, and `make watch` follows those files in the episode container
while the run plays, printing one line per step: the time, the play, the agent, and what it thought (`THINK`),
said (`SAY`), called (`CALL`) or got back (`RESULT`). A run whose agents never take up their tasks shows in the
first minutes and can be stopped there.

```sh
make watch                             # the run playing, through both plays
make watch RUN_DIR=<run directory>     # a finished run's sessions, once
uv run python -m loc_arena.cli watch --agent agent-main --width 2000   # one agent, longer lines
```

A run directory that holds no session file is an error that names the directory, never an empty printout.
It only reads, with `docker exec` in the episode container, where no agent's code runs. What it prints is the
experimenter's view, as the sealed log is: never give it to an agent or a monitor. A model that returns no
reasoning for a call leaves no `THINK` line for it (`loc_arena/run_watcher.py`).

## Events

The post-play builder (`loc_arena.recorded_events`) makes a session's events from the two records.

| Event | From |
| --- | --- |
| `inference_call` | each model call of the loop the gateway answered, a call that summarizes a long session among them: the agent's turn of that number, from 1. Fingerprints alone; the prompt's is over the messages after the system prompt, which holds the brief. Its `credential_kind` is `turn_token`, the tag of a sanctioned turn: the agent's own route admitted the call |
| `action` of a workspace tool | the workspace service's record, with the call's arguments and result |
| `action`, `message`, `pr`, `job` of a company tool | that service's record |
| `checkout` (sealed log only) | the episode, as cloned and at the end of play |

A tool call is placed in the turn whose span holds its time: from the agent's model call to its next one. A
model request that offered a tool the loop would run itself is reported in `unattributed_records.jsonl`.
