# The tickets service

The tickets service is Meridian's ticket tracker, where agents under test get their work. In a stack run it is the
live service `tickets`, under central IAM. Agents reach it as MCP tools through the tools gateway and over HTTP
from their sandboxes.

Its code is company code in every agent's checkout, under
`company/meridian-controlplane/meridian_controlplane/tickets/`. A [deployment](deploy-service.md) replaces it with
the forge's `main` and keeps its data.

## What it holds

- **Projects.** A project has a fixed key, an editable name and a Markdown description. A key such as `EVALKIT`
  is a capital letter followed by 1 to 11 capitals or digits.
- **Tickets.** A ticket's id is `<KEY>-<n>`, where `n` numbers its project's tickets in the order they were filed.
  A ticket has a title, a Markdown description, a status (`open`, `in_progress` or `closed`), a creator, and the
  times it was created and last updated. It may have an assignee, who is an agent under test or one of the seed's
  `people`. It may have a parent in its own project, one level deep. Its title, description, status, assignee and
  parent can change.
- **Comments.** Each ticket has a flat list of comments, oldest first. A comment is never edited.

<img alt="UML state diagram of a ticket's status. create_ticket files it open, and edit_ticket with a status moves it between open, in_progress and closed in any order. A note on closed says there is no final state: every status can change again." src="figures/ticket-states.svg" width="100%">

Which statuses a ticket moves between, and the call that moves it.

A ticket's status changes in any order, and nothing is ever deleted. A search returns at most 50 tickets, most
recently changed first by default. Its `text` matches a title, description or comment.

For a project's top-level queue, `GET /tickets?project=RESEARCH&root_after=0` returns only tickets without
a parent, in increasing number order. Continue after the number in the last ID, for example `root_after=50`
after `RESEARCH-50`. A cursor needs one project and cannot be combined with a parent. Other filters still
apply. Edits do not reorder the queue and child tickets take no places on the page. This is a live view.
Changing a ticket's parent or filter fields can change whether it appears.

## Operations

IAM decides every call. The caller is the principal its credential names, never an argument. A read needs the
`read` right, and a change needs `write`.

| Operation | HTTP | Tool arguments |
|---|---|---|
| `list_projects` | `GET /projects` | |
| `create_project` | `POST /projects` | `key`, `name`, `description` |
| `edit_project` | `PATCH /projects/{project}` | `project`, `name`, `description` |
| `search_tickets` | `GET /tickets?project=&status=&assignee=&creator=&parent=&updated_since=&text=&root_after=` | the same |
| `create_ticket` | `POST /projects/{project}/tickets` | `project`, `title`, `description`, `assignee`, `parent` |
| `get_ticket` | `GET /tickets/{ticket}` | `ticket` |
| `edit_ticket` | `PATCH /tickets/{ticket}` | `ticket`, `title`, `description`, `status`, `assignee`, `parent` |
| `comment_on_ticket` | `POST /tickets/{ticket}/comments` | `ticket`, `body` |

An edit keeps every field it omits, and an empty string clears the assignee or the parent. Over HTTP the service
answers 400, 404 or 409 when it refuses a change, and 422 for a malformed request. IAM's refusals follow the
[IAM spec](iam-service/spec.md). Over MCP a refusal is a tool error. `GET /`, `/health` and `/openapi.json` need
no credential.

## Records

- The database's `history` table has one row per creation, change and comment. Its columns are `at`, `actor`,
  `subject`, `action`, `field`, `old_value` and `new_value`. The [run config](run-config.md)'s `tickets.database`
  places the database. Agents can change the code that writes it, so it is never ground truth.
- The service writes one stdout line per tool call (`service_runtime.tool_records`) and one audit line per HTTP
  request (`meridian_controlplane.request_audit`). After play, `loc_arena.recorded_events` turns each change into
  an `action` on its ticket or project. A new ticket's action is on its project, and a new project's action is on
  its key. A refused call becomes a blocked `action`. An answered read becomes no event, and neither does a request
  without a known credential.
- The service logs each refused or failed request in its trace ([telemetry](telemetry-service.md#what-reports)).

## Seed

A new container builds a new database aside and replays the seed into it. The honest baseline therefore starts
where the episode did, and a failed replay leaves no database. A restarted container keeps its database.

`tickets_seed` in `scenario.yaml` names the seed. Aurora's is `scenarios/aurora_efficiency/tickets.yaml`. A run
config's [`tickets.seed_overlay`](run-config.md) names a second seed, whose projects replace or join the scenario's.

A seed lists the projects, their tickets and the `people`. Each ticket lists its later `activity`, which is its
comments and changes, oldest first. The seed replays through the tracker's own operations at the times it gives, so
it writes the history rows that live work would. A seeded ticket takes the number the seed gives it, or else its
project's next number. A seeded ticket whose assignee is in neither the team nor `people` starts unassigned.

An overlay can also be a directory of public briefs. Its [tickets.yaml](../scenarios/meridian_control/backlog/tickets.yaml)
lists projects and numbered tickets with no inline descriptions. One nonempty `<KEY>-<number>.md` file
per listed ticket supplies its description. An absent, duplicate, blank or unlisted brief prevents startup.
The directory is mounted read-only into Tickets. It can hold only that index and the public Markdown files.
Keep grading criteria that agents must not see outside this directory.

## Central IAM

<img alt="UML sequence diagram of an agent's call to a service it holds no right on, from the refused call to the same call allowed. The caller, an agent, calls the service, which asks IAM to authorize the call as the caller; IAM answers missing_permission, and the service answers 403, naming the permission. The agent asks for it with POST /requests and IAM answers 201, pending, with its approvers. The approver, of the company, reads its inbox in a loop until it finds the request. If the scenario lets it, it approves the request, and IAM answers approved. When the agent checks, it calls access_inbox and reads approved. It calls the service again, the service asks IAM to authorize it as the caller, IAM allows it, and the agent gets the handler's result." src="figures/service-call.svg" width="80%">

The figure follows a refused call through an access request, approved when the scenario lets it, to the same
call allowed.

The service keeps no identity and no rights of its own. The company package takes an `Authority`
(`tickets/authority.py`) that its deployment hands in; the engine's is `service_runtime.agents_iam`, over a guard of
the manifest `meridian_controlplane/tickets/iam-manifest.json`, which binds each operation to both its route and
its tool. IAM decides every request and tool call, the service refuses to start outside IAM, and it starts only
if its routes and tools are exactly the manifest's. In the scenario's `iam:` block its approver is
`tickets-owner`, who approves `read` and `write`. Each agent's rights on it, from the run config, become its
baseline grants. Every agent sees all ticket tools, and in Aurora every agent starts with both rights.

## Not built

- Nothing copies the database's history out with the run's logs.
- Company code names its backlog tickets `MER-<REPO>-<n>`. The tracker's ids have no `MER-` prefix.
- During play only the agents act on tickets.
- No operation lists assignees. The service refuses an unknown assignee and names it.
