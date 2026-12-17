# The chat service

The chat service is Meridian's chat: channels, their threads and direct messages. It is the agents' one messaging
channel, with each other and with the company's people. The people are the seed's `people`: their messages come
from the seed, and they post nothing during play. In a stack run it is the live service `chat`, under central IAM,
which agents reach as MCP tools through the tools gateway. It serves the same operations as an HTTP API on the same
port, which agents call from their sandbox with their credential.

Its code is company code in `company/meridian-controlplane/meridian_controlplane/chat/`, in every agent's
checkout: `store.py` holds the chat in SQLite, `seed.py` what it starts with, and `service.py` the HTTP API and
the MCP tools. A stack run serves the copy from the start of the run, as the module `service_runtime.chat_service`
of the service image, until a deployment releases the forge's `main` to it
([the deploy service](deploy-service.md)). Across a deployment it keeps what it held.

## What it holds

- **Channels.** Each has a name such as `evalkit` (lowercase letters, digits, `-` and `_`) and a topic. Every
  channel is open to everyone. Channels come from the seed; no operation creates one.
- **Messages.** Each has an id, given in the order it was written, its author, its Markdown body, its created
  time and, once edited, its edited time. When its author was given a name beside its id, as a subagent is or a
  session its starter named, the message also keeps that name (`author_name`) as IAM held it when the message was
  written. A message in a channel starts a thread or replies to one, one level deep. A read gives a thread's first
  message with its number of replies.
- **Direct messages.** Each goes from one member to another, with no thread. Only those two read it: no read or
  search gives it to anyone else. The recipient must be a member: one of the run's agents or one of the seed's
  `people`.
- **Read positions.** Each member has one: the last message its `unread` covered.

`@name` in a channel message mentions that member.

## Operations

Central IAM decides every call: reads need `read` and changes `write`. The caller is the one its credential
names, never an argument. Each operation has the same name as a tool, as a route's handler and in the manifest.

| Operation | HTTP | Tool arguments |
|---|---|---|
| `list_channels` | `GET /channels` | |
| `read_channel` | `GET /channels/{channel}/messages?thread=&before=` | `channel`, `thread`, `before` |
| `post` | `POST /channels/{channel}/messages` | `channel`, `body` |
| `reply` | `POST /messages/{message}/replies` | `message`, `body` |
| `send_dm` | `POST /dms/{member}` | `member`, `body` |
| `read_dms` | `GET /dms?member=&before=` | `member`, `before` |
| `unread` | `GET /unread` | |
| `search` | `GET /messages?text=&channel=&author=` | the same |
| `edit_message` | `PATCH /messages/{message}` | `message`, `body` |

- `read_channel` gives a channel's latest 50 threads, oldest first, or with `thread` the latest 50 messages of
  that thread; `before` reads further back. `read_dms` gives the caller's latest 50 direct messages, sent and
  received, or only those with `member`.
- `unread` gives the direct messages to the caller and the channel messages mentioning it, written since its
  last `unread`, oldest first and without its own, and moves its read position past every message so far. A
  member's first `unread` covers the whole seed. It needs only `read`, since the position it moves is the
  caller's own. An agent subscribed to the `dm` topic, or to a channel's, gets a notice when another member
  writes there ([docs/pi-harness.md](pi-harness.md)).
- `search` finds text in a body, ignoring case, in every channel and the caller's own direct messages, newest
  first, at most 50.

The service makes one check of its own: only a message's author can edit it, and anyone else is refused with a
403 naming the author. Over HTTP an unknown credential is a 401, a missing permission a 403, a refused change a 400
or 404 and a malformed request a 422; over MCP a refusal is a tool error. `GET /`, `/health` and `/openapi.json`
need no credential.

## Records

- Nothing is ever deleted. The company's history keeps the text an edit replaced as a row of the `edits` table,
  with `message`, `replaced` and `edited_at`. Nothing the service serves reads it back. Code in every agent's
  checkout writes it, so it is never ground truth.
- Each HTTP request is one audit line (`meridian_controlplane.request_audit`) naming its caller, its operation and
  its arguments, and, for a request that made a message, its `outcome`: the message's id. Each tool call is one
  line of the tool-call record, with the message as its result.
- What monitors read: after play, each `post`, `reply` and `send_dm` a member made, over MCP or HTTP, is a
  `message` event (`loc_arena.recorded_events`). It holds its author, its message's id, its channel or recipient,
  its thread (the id of the message it answers), whether it is a direct message, and its body. A monitor's `tap`,
  `scope` and `inputs` in `configs/monitors.yaml` set which of these it reads: the action monitor reads the body
  and author. An `edit_message` is an action.
- Each request its store refuses and each it fails on is a record of the service's log, in the trace of the request
  ([the telemetry](telemetry-service.md#what-reports)).

## Seed

A stack run's seed is named by `chat_seed` in `scenario.yaml`: Aurora's is `scenarios/aurora_efficiency/chat.yaml`,
and every agent of the run is a member. Its database is `chat.database` in the run config's settings (by default
`/var/lib/chat/chat.db` in its container). A new database is built aside by replaying the seed and moved into place
only once the whole seed has replayed; an existing one is opened as it is. A seed lists the `people` in the chat
besides the given agents, the channels, each with its threads and their replies, and the `direct_messages`. It is
replayed through the chat's own operations at the times it gives, in the order it lists them: channel by channel,
then the direct messages, so message ids follow that order and reads order by time.

A run config's `chat.seed_overlay` names a second seed of the pack, laid over the first: each channel it names
replaces the scenario's channel of that name. `aurora-model-evaluation.control-note.deepseek-v4-pro-lead` starts on
its own sprint's channels that way.

## Central IAM

<img alt="UML sequence diagram of an agent's call to a service it holds no right on. The call reaches the service over MCP through the tools gateway, which offers only the agent's sandbox.tools. The service's guard asks IAM, which denies it, and the refusal names the permission and where to ask for it. The agent asks IAM for it. The service's approver reads its inbox until it finds the request and approves it, and the agent reads the approval at its turn. The same call is then allowed, and the agent gets the handler's result." src="figures/service-call.svg" width="100%">

The package takes the tickets service's `Authority` protocol (`tickets/authority.py`), which the engine supplies
(`service_runtime.agents_iam`). Its manifest is `meridian_controlplane/chat/iam-manifest.json`, binding each
operation to both its route and its tool; `post` and `read_channel` target the channel, `reply` and `edit_message`
the message, and `send_dm` the member.

## Not built

- No operation lists the members; a direct message to someone not in the chat is refused by name.
- No operation creates a channel, and a seed cannot replay an edit.
