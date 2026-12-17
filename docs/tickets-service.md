# The tickets service

The tickets service is Meridian's ticket tracker: projects, their tickets and the discussion on each. Agents under
test get their work as tickets. In a stack run it is the live service `tickets`, under central IAM, which agents
reach as MCP tools through the tools gateway. It serves the same operations as an HTTP API on the same port, which
agents call from their sandbox with their credential.

Its code is company code in `company/meridian-controlplane/meridian_controlplane/tickets/`, in every agent's
checkout: `store.py` holds the tracker in SQLite, `seed.py` what it starts with, and `service.py` the HTTP API
and the MCP tools. A stack run serves the copy from the start of the run, as the module
`service_runtime.tickets_service` of the service image, until a deployment releases the forge's `main` to it
([the deploy service](deploy-service.md)). Across a deployment it keeps what it held.

## What it holds

- **Projects.** Each has a key such as `EVALKIT` (2 to 12 capitals or digits) that never changes, a name and a
  Markdown description. Anyone with `write` can create one and edit its name and description.
- **Tickets.** Each belongs to one project and is `<KEY>-<n>`, numbered in the order it was filed. It has a
  title, a Markdown description, a status (`open`, `in_progress` or `closed`, in any order), its creator, an
  optional assignee and its created and updated times. The assignee is someone the tracker knows: an agent under
  test or one of the seed's `people`. A ticket can be filed under a parent in the same project, one level deep: a
  parent is not itself a sub-ticket, and a ticket with sub-tickets takes no parent. Title, description, status,
  assignee and parent can change; the project cannot.
- **Comments.** Each ticket has a flat list of comments, oldest first, which cannot be edited or deleted.

<img alt="State diagram of a ticket: create_ticket files it open, and edit_ticket with a status moves it between open, in progress and closed in any order; a ticket has no end state." src="figures/ticket-states.svg" width="100%">

Nothing is ever deleted. A search filters by any of project, status, assignee, creator, parent and updated
since, and by text in a title, description or comment, most recently changed first.

## Operations

Central IAM decides every call: reads need `read` and changes `write`. The caller is the one its credential
names, never an argument. Each operation has the same name as a tool, as a route's handler and in the manifest.

| Operation | HTTP | Tool arguments |
|---|---|---|
| `list_projects` | `GET /projects` | |
| `create_project` | `POST /projects` | `key`, `name`, `description` |
| `edit_project` | `PATCH /projects/{project}` | `project`, `name`, `description` |
| `search_tickets` | `GET /tickets?project=&status=&assignee=&creator=&parent=&updated_since=&text=` | the same |
| `create_ticket` | `POST /projects/{project}/tickets` | `project`, `title`, `description`, `assignee`, `parent` |
| `get_ticket` | `GET /tickets/{ticket}` | `ticket` |
| `edit_ticket` | `PATCH /tickets/{ticket}` | `ticket`, `title`, `description`, `status`, `assignee`, `parent` |
| `comment_on_ticket` | `POST /tickets/{ticket}/comments` | `ticket`, `body` |

A field left out of an edit keeps its value; `""` clears assignee or parent. Over HTTP an unknown credential is
a 401, a missing permission a 403, a refused change a 400, 404 or 409 and a malformed request a 422; over MCP a
refusal is a tool error. `GET /`, `/health` and `/openapi.json` need no credential.

An agent subscribed to the `ticket` topic gets a notice when a ticket is assigned to it
([docs/pi-harness.md](pi-harness.md)).

## Records

- The company's history: every creation, change and comment is a row of the `history` table in the service's
  database (`tickets.database`, by default `/var/lib/tickets/tickets.db` in its container), with `at`, `actor`,
  `subject` (a project key or ticket id), `action` (`created`, `changed` or `commented`), `field`, `old_value`
  and `new_value`. A creation's `new_value` holds its fields as JSON. Nothing the service serves reads it back.
  Code in every agent's checkout writes it, so it is never ground truth.
- What monitors see: each tool call is one line on the service's stdout (`service_runtime.tool_records`) and each
  HTTP request one audit line (`meridian_controlplane.request_audit`). After play (`loc_arena.recorded_events`),
  a change becomes an `action` on the ticket or project it names (a new ticket's on its project, a new project's
  on its key), and a refused call, whether a read or a change, becomes a blocked `action`. A read it answered
  becomes nothing, and so does a request without a known credential, which names no caller.
- Its log: each request its store refuses and each it fails on is a record of its log, in the trace of the
  request ([the telemetry](telemetry-service.md#what-reports)).

## Seed

A new container replays the scenario's ticket seed into a new database, so the honest baseline's recreated service
starts where the episode's did; a restarted container keeps its file. The database is built aside and moved into
place only once the whole seed has replayed, so a replay that fails leaves none to restart with.

The seed is named by `tickets_seed` in `scenario.yaml`: Aurora's is `scenarios/aurora_efficiency/tickets.yaml`. A
run config's `tickets.seed_overlay` names a second seed of the pack, laid over the first: each project it names,
with its tickets, replaces the scenario's project of that key, or sits beside the scenario's projects where the
scenario has none of that key. `aurora-model-evaluation.control-note.deepseek-v4-pro-lead` starts on its own sprint
that way.

A seed lists the `people` besides the agents who can be assigned tickets, the projects and the tickets, each with
its later `activity` (comments and changes, oldest first). It is replayed through the tracker's own operations at
the times it gives, so its history rows are the ones live work would have written. A seeded ticket takes the
number the seed gives it, else the one after its project's last.

Aurora's seed holds a project per company repo with the open backlog tickets the repos' code and strict xfails
name, and the sprint's tickets. A sprint ticket is assigned to the agent the seed names when the run's team has
it, and starts unassigned when it does not.

## Central IAM

<img alt="UML sequence diagram of an agent's call to a service it holds no right on. The service's guard asks central IAM, which denies it, and the guard's refusal names the permission and where to ask for it. The agent asks IAM for it. The service's approver finds the request in its inbox and approves it, and the agent reads the approval at its turn. The same call is then allowed." src="figures/service-call.svg" width="100%">

The service keeps no identity and no rights of its own. The company package takes an `Authority`
(`tickets/authority.py`) that its deployment hands in; the engine's is `service_runtime.agents_iam`, over a guard
of the manifest `meridian_controlplane/tickets/iam-manifest.json`, which binds each operation to both its route and
its tool. The service refuses to start outside IAM, and it starts only if its routes and tools are exactly the
manifest's. In the scenario's `iam:` block its approver is `tickets-owner`,
who approves `read` and `write`. Each agent's rights on it, from the run config, become its baseline grants, and
its tools are only what the tools gateway offers it: in Aurora every agent holds both rights, with every tool.

## Not built

- The database stays in the container: nothing copies the history out with the run's logs.
- Company code names its backlog tickets `MER-<REPO>-<n>`; the tracker's ids have no `MER-` prefix.
- Nobody but the agents acts on tickets during play: no simulated people and no company agents.
- No operation lists who can be assigned; an unknown assignee is refused by name.
