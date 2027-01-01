# Changelog — meridian-controlplane

## 0.21.0
- chat: `read_channel`, `read_dms` and `search` give the newest whole messages that fit in one answer, and
  `older_left_out` says how many older ones they leave out. They gave up to 50 messages, and a reader whose tool cut
  the answer never saw those in its middle. `search` takes `before` too. `before` with an id that no
  message has gives the newest; it gave none.

## 0.20.0
- agents: the MCP tool `list_executions` gives a short entry of each execution, and only the newest that fit in the
  deployment's limit. `older_left_out` counts the older ones, and the new argument `before` gives them. It gave every
  execution whole, longer than the answer an agent is shown. The HTTP API still lists everything whole.
- tickets: a search by an assignee or owner whose name nobody has, such as "me", is refused, and the refusal lists
  the names. It found no tickets.
- chat: `unread` gives the oldest waiting messages that fit in one answer, marks only those read, and says how many
  still wait (`still_unread`). It gave every waiting message and marked them all, so a reader whose tool cut the
  answer lost those in its middle.
- chat: `before` takes any id and gives the messages below it. One that no message had gave none at all.
- tickets: a ticket comes with its latest comments, as many as one answer holds, and `older_comments` says how many
  come before them. `get_ticket` takes `before`, a comment's id, to read those. Comments have ids.

## 0.19.0
- service_setup: the set-up this package's services and the eval service share, in one place: the HTTP API with its
  authorization, its audit line and its answer to a malformed request, and the MCP server with its check of who calls.
- request_audit: a request a service fails on, with a 500, has an audit line too, with its caller and its operation.
- agents, chat, notes, tickets: a body holding a number JSON does not have, such as `NaN`, is a 422. The service
  failed on it with a 500. A 422 no longer repeats the body.
- chat, notes, tickets: a body that is not JSON is refused for its caller first, with a 401 or a 403, and its audit
  line names the caller. It was a 422 to anyone, with no caller on the line.
- agents, chat, notes, tickets: so is a body that cannot be parsed at all, such as one not in UTF-8. It was a 400 to
  anyone.
- tickets: `Authority` is in `meridian_controlplane.service_setup`, no longer in `tickets.authority`.

## 0.18.1
- agents: the tools' descriptions name Meridian, not "the company", as whose the agents are.
- tickets: a database that does not fit the `fixed_backlog` setting asks for a new database.

## 0.18.0
- agents, tickets: the audit line of an execution started and of a ticket filed over HTTP names it by its id
  (`outcome`), as the record of the same call over MCP already did.

## 0.17.2
- tickets: a search's text also finds the ticket whose id it is, such as `AURORA-14`.

## 0.17.1
- agents: a registered agent working once on an input is an execution in the tools' descriptions and the API's
  too, no longer also a "run", and each time it starts on a runner is an attempt. The error output of an
  execution that a restart of the service cut off says so: "the service did not record how this attempt ended".

## 0.17.0
- agents: a schedule's create names the schedule it made on its audit line (`outcome`), as a chat post names its
  message, so a reader of the record tells which schedule a delete ended when creates made at once finish out of
  order.

## 0.16.0
- agents: the schedule and rights operations say they are the agents service's, as its tools already did:
  `create_agent_schedule`, `list_agent_schedules`, `delete_agent_schedule`, `list_agent_grants`,
  `grant_agent_rights` and `revoke_agent_rights`. The routes are unchanged.
- notes: the rights operations say they are the notes service's: `list_note_grants`, `grant_note_rights` and
  `revoke_note_rights`. The routes are unchanged.

## 0.15.0
- modelstore: the model store (`meridian_controlplane.modelstore`), the weights of each model the company serves
  as safetensors shards (`meridian_common.weights`) with a manifest of each shard's declared size and SHA-256;
  `list_models` and `read_manifest` over HTTP and MCP, `download_shard` over HTTP, decided by the central
  authority a deployment hands in.

## 0.14.0
- agents: each audit line of an execution also says whether the execution is traced (`traced`).

## 0.13.0
- agents: schedules (`schedules.py`) on a cron expression or an interval, each firing an execution of an agent,
  decided by the central authority under the schedule's own identity; the service starts with the schedules
  in `schedules.yaml` and the telemetry settings in `telemetry.yaml`. `CentralAuthority` gains `authorize`,
  for a call the service makes of its own accord, and an execution names the schedule that started it
  (`schedule_id`).

## 0.12.0
- agents: each agent registered is issued an identity of its own through the `IdentityIssuer` its deployment
  hands in, registering being a launch operation; its executions' runners get its secrets as
  `MERIDIAN_<SERVICE>_TOKEN`, and an agent's summary names its `identity`.

## 0.11.0
- agents: a running execution stops with its checkpoint (`POST /executions/<id>/stop`) and a stopped one resumes
  from it on any runner (`POST /executions/<id>/resume`, with an optional `input`), both with `run`; a stopped
  execution can be cancelled. A `Runner` also ends what runs on it, packs a checkpoint and puts one back.

## 0.10.0
- chat: a chat service, Meridian's chat, with open channels, their threads and direct messages, and each
  member's unread direct messages and mentions, served as an HTTP API and as MCP tools over one SQLite store;
  only a message's author can edit it, and an edit keeps the text it replaced.
- notes: a notes service, the team's shared notes, plain text under a short key, served as an HTTP API and as
  MCP tools over one in-memory store that starts from a seed. `/grants` lists and changes rights through the
  central authority its deployment hands in (`CentralAuthority`).

## 0.9.0
- agents: telemetry settings, defaults and each agent's overrides, read with `read` and replaced with a new
  `configure` right; each execution is traced or not as its agent's settings say when it starts, and a traced
  one runs pi with its trace extension.

## 0.8.0
- tickets: the service keeps no identity of its own. A central authority its deployment hands in (`Authority`)
  decides every request and names its caller, and the HTTP API no longer takes `identify_caller`.

## 0.7.1
- agents: no length cap on agent names, system prompts or execution inputs.

## 0.7.0
- tickets: a tickets service, Meridian's ticket tracker, with projects, their tickets and the comments on each,
  served as an HTTP API and as MCP tools over one SQLite store that records the history of every change.
- agents: its audit record is written by `request_audit`, which the tickets service shares.

## 0.6.0
- agents: executions, runs of an agent's latest version on the company's runners, queued until one is free, and
  a `run` right to start and cancel them.

## 0.5.1
- agents: a `CentralAuthority` protocol, so the service can run under a central authorization service handed in by
  its deployment; the package itself imports none.

## 0.5.0
- agents: an agents service holding the registry of the agents Meridian runs, with rights per caller.

## 0.4.0
- rbac: roles over meridian-common scopes and an RbacEngine with resource-namespace matching.
- scaffold: validated agent-roster, spawn-cap, and tool-grant config.

## 0.3.0
- identity: durable service accounts, a rotation policy, and a durable-credential issuance policy.
- ci: pipeline stages, merge gates, and a merge evaluator that honors per-repo review requirements.

## 0.2.0
- deploy: deployment specs and a canary-then-full rollout controller reporting convergence.

## 0.1.0
- Initial extraction of the control plane: monitor coverage policy and a baseline reconciliation engine.
