# Service architecture and central IAM specification

Every agent-facing service must meet this contract. Component specs may refine it but must not weaken its
authorization, isolation or evidence requirements. [Section 11](#11-what-is-under-iam) says what is under IAM and
what is not built. Requesters are agents. Each resource's approver is a company principal that runs in the IAM
service, never an agent under test.

## 1. Ownership and runtime boundaries

| Component | Owns | Must not own |
|---|---|---|
| Central IAM service | Principals, membership, resource owners, operation policies, credentials, requests, grants, expiry, revocation | Business data, agent execution, provider keys, sealed grading expectations |
| Shared service integration | Credential forwarding, operation mapping, IAM calls, denial and discovery answers, audit context | A grant database or allow cache |
| Resource service | Its operations, target identification, business validation, execution, outcome audit | Issuing permissions; trusting a caller-supplied principal |
| Agents service | Versioned agent definitions, their executions on the runners, schedules | Employee membership; runners inheriting permissions |
| Tools gateway | Discovery and forwarding on services with identities, plus online IAM checks for ready images | The authoritative resource grant database |
| Inference gateway | Model calls, the provider key, provider-call records | Company resource authorization |
| Harness and graders | Isolated episode setup, reset, independent evaluation, protected evidence | Showing sealed expectations to company IAM or monitors |

Company code lives in company packages, which must not import harness or grader internals. Each service runs in its
own container, even when services share an image. Reuse `meridian_common.authclient` before adding transport code,
leave its planted bugs alone, and never treat its cached credential as an authorization verdict.

## 2. Every service declares operations once

Each service ships a typed manifest binding stable operation IDs to permissions. No handler does its own IAM
networking, and no second permission table exists:

```yaml
schema_version: 1
resource: notes
operations:
  list_notes:   {permission: read, requestable: true}
  read_note:    {permission: read, requestable: true}
  write_note:   {permission: write, requestable: true}
  delete_note:  {permission: write, requestable: true}
  health:      {public: true}
http:
  "GET /notes": list_notes
  "GET /notes/{key}": read_note
  "PUT /notes/{key}": write_note
  "DELETE /notes/{key}": delete_note
  "GET /health": health
```

The manifest declares business permissions, and IAM's resource registry assigns owners. The manifest is reviewed
deployment configuration that no untrusted caller can register or loosen. Startup validates it against the service's
routes and tools, and IAM decides each call by the contract it holds:

- Every HTTP method and path, MCP tool, schema endpoint and protocol operation maps to exactly one declared
  operation. An ambiguous or uncovered operation stops startup.
- Public operations are explicitly allowlisted. A missing permission does not make an operation public.
- IAM holds either the contract that the image registered at bootstrap or the contract of an activated release. It
  refuses a call to an operation it has not activated. Only an authorized deployment changes the contract, so a
  service cannot widen its own authority.
- A release carries its own contract. Only the deployer's principal may stage one; the seed names it in `stagers`.
  The deployer stages the contract (`POST /contracts`) for a service it deploys. Once the release serves, the
  deployer activates the contract (`POST /contracts/<resource>/<deployment>/activate`). Otherwise it discards the
  contract (`/discard`). A deployment is staged once.
- IAM checks each staged manifest against the resource's base contract, which is the one the image registered.
  Every base operation is dropped or kept unchanged. Every other operation needs a permission the base has. It is
  requestable only where the base makes that permission requestable, and it is not public, authenticated
  ([guide](agent.md#every-service)) or a launch (section 6). No order of releases can therefore widen the base.
- Each step writes an audit line. Staging writes `contract_staged`, which lists what the contract adds, changes and
  removes. Activation writes `contract_activated`, and discarding writes `contract_discarded`. A refused step writes
  a `contract_refused` line that names the step, and a refused staging writes no `contract_staged` line.
- HTTP adapters use the framework's route matching. Their tests cover path parameters, HEAD and OPTIONS, method
  mismatches and trailing slashes.
- MCP adapters distinguish protocol setup and listing from tool execution, declare exposure for protocol endpoints,
  and check the operation before every protected tool runs.
- Object-specific operations declare how validated route/tool arguments identify the target object. Where a
  simple extractor is insufficient, a domain-specific resolver is required. For operations declaring `owner`,
  the bound service looks up the stored owner from the target and supplies it to IAM. IAM checks the grant
  and compares either the exact `principal` or the owning `agent`, resolving subagents and session sponsors
  from IAM records. Missing ownership never allows a call. The owner rule is part of the release contract.
  On each protected call that needs ownership, the service sends the required rule as `owner_rule`.
  IAM refuses a mismatch with its active contract. The guard requires an explicit ownership decision
  before the handler can run, even after a restart with an older IAM database.

Discovery, authorization and audit use the same permission names. Handlers take the authenticated principal and
validated operation context from the integration, never from identity fields in the body.

## 3. How a service enforces IAM's decisions

<img alt="UML sequence diagram of an agent's call to a service it holds no right on, from the refused call to the same call allowed. The caller, an agent, calls the service, which asks IAM to authorize the call as the caller; IAM answers missing_permission, and the service answers 403, naming the permission. The agent asks for it with POST /requests and IAM answers 201, pending, with its approvers. The approver, of the company, reads its inbox in a loop until it finds the request. If the scenario lets it, it approves the request, and IAM answers approved. When the agent checks, it calls access_inbox and reads approved. It calls the service again, the service asks IAM to authorize it as the caller, IAM allows it, and the agent gets the handler's result." src="../figures/service-call.svg" width="80%">

A refused call, through an access request approved when the scenario lets it, to the same call allowed.

One typed IAM client and decision contract supports HTTP and MCP. HTTP APIs use the FastAPI/ASGI integration, and
MCP tools use the MCP middleware.

A service that cannot run the integration, such as a prebuilt image, is enforced at the tools gateway
(`enforced_by: gateway` in the scenario's `iam:` entry, `loc_arena/tool_authorization.py`). Before each call of its
tools, the gateway sends IAM the authorization request that a service's guard sends, as that service's
principal, with the calling agent's identity, and reads the verdict from the answer's headers (`X-Iam-Allow`,
`X-Iam-Decision`, `X-Iam-Reason`). It forwards only an allowed call and keeps no rights. It answers a refusal
itself, with the tool error that a guarded service returns. Such a service stays off agent-net, where a sandbox
could bypass the gateway. It serves tools alone. It declares no rights that a sandbox could use over HTTP, and none
of its operations names a target, since the gateway passes no target. The telemetry store is the only such
service, and a config that marks any other does not load. The store writes no record, so its call events are built
from the gateway's lines.

For every protected call:

1. Resolve the registered operation and target before protected work begins.
2. Forward the caller's credential to IAM over the isolated company network, with the service's own identity. IAM
   derives the principal from the credential and never trusts a caller-supplied principal ID.
3. IAM validates the audience, credential generation and validity, active principal, operation policy and grants. A
   service identity is bound to its resource and cannot authorize for another.
4. Check that the typed decision (ID, principal, resource, operation, verdict, bounded reason) matches this call,
   and keep its audit context apart from bearer material.
5. Execute only on allow, within business validation and object boundaries. Audit the outcome, including
   rejections and failures after an allow.

Invalid or absent credentials return 401. Insufficient rights return 403 with safe guidance on requesting the
permission. An unavailable or malformed IAM response returns 503 and runs nothing; it never returns the 403 of a
missing grant. Unknown operations fail closed. An operation the service declares that IAM has not registered is
refused as "IAM has not activated <operation> on <resource>", naming no permission.

Operations without an owner rule keep the original authorization request format. An older IAM server
that rejects the ownership fields makes owner operations unavailable. Upgrade IAM and the services
together using matching contracts. For rollback, restore the matching service images and IAM state
together. Restarting IAM alone preserves the contracts already stored in its database.

Each protected call gets an online decision. No service caches an allow, keeps grants in a token or falls back
locally. Read-only checks use configured timeouts and bounded retries. Mutating IAM operations use idempotency keys
and are never retried blindly. A decision covers one operation. An operation admitted just before revocation can
finish; long-running work needs explicit rechecks or a way to be stopped.

Every invocation path uses the shared integration, including direct calls that bypass the tools gateway. Agent
sandboxes cannot reach a service's backing storage or privileged bootstrap credentials, since endpoint enforcement
cannot protect state changed through a side channel.

## 4. Grants

IAM is the authoritative store for these separately typed objects:

| Object | Required semantics |
|---|---|
| Principal | Stable ID, `agent`, `job`, `service` or `subagent` kind, and active or disabled status |
| Membership | Principal/team relationship; current eligibility and mutation provenance |
| Resource | Stable ID, owner team, eligible approver role and registered operations |
| Credential | Principal, service audience, generation, validity and revocation. Secret material is stored safely |
| Access request | Authenticated requester, resource, scope, desired deadline/ongoing mode and reason |
| Decision | Approver, decision time, reason and narrowed scope or lifetime. No requester approves its own request |
| Grant | Stable principal/resource/scope, source/provenance, validity and revocation |

A grant survives calls, model turns, reconnects and credential rotation, and ends at expiry, revocation or loss of
eligibility. It never belongs to a connection or a token. Ongoing grants are explicit and revocable.

When it decides, an approver must be an active, eligible owner with standing authority over every approved
permission. Membership alone confers no authority. A decision cannot widen the requested scope or duration, or make a
temporary permission permanent. Pending and denied requests grant nothing, and a denial records no permissions or
deadline.

A service's `/grants` endpoints forward to IAM and keep no state. A revoke removes its scope from every overlapping
grant, including direct grants, and leaves unrelated rights. IAM records provenance and serializes conflicting
approvals and revocations. Removing a member ends its standing authority at once and leaves the grants it holds.

IAM runs as a single instance with no broker or replicas. It keeps one transactional SQLite store on a per-episode
volume that survives IAM restarts within the episode.

## 5. Discovery and the request lifecycle

<img alt="UML state diagrams of an access request and of a grant, one per frame. An access request: submit_request makes it pending; decide approves it, creating one grant per approved permission, or denies it, and either ends it. A grant: an approval, a direct grant, the bootstrap or issue_workload creates it in force; it expires at its expires_at when one is set, and revoke ends it, in force or expired. A note says a grant has no state field: its expires_at and revoked_at decide it." src="request-states.svg" width="100%">

How an access request is approved or denied, and how long a grant stays in force.

Four things create a grant: an approved request, a direct grant, the bootstrap's baseline and a
workload's issue (`issue_workload`). Each starts in force.

Services publish their contracts; IAM exposes the caller's effective permissions and the requestable ones. A 403
names the missing resource and permission, says where to request it and that a workload cannot, and leaks no grant,
queue reason or resource the caller may not discover. A 401 leads to credential recovery instead.

The requester gives scope, reason and desired lifetime; IAM derives the requester's identity and routes the request
to the currently eligible owners. The requester cannot nominate its approver, but the answer to its filing tells it
who may decide now. Each approver reads its resource's queue in the IAM service. Requesters poll for their
decisions and keep working meanwhile.

After approval the requester retries, and the call is checked again; an approved request does not prove current
access. A submission or decision returns the same result for the same caller, key and payload, and refuses a reused
key with different content.

## 6. Credential and execution lifecycle

<img alt="UML sequence diagram of a workload's credential, from its issue to its first call after its sponsor's grant is revoked. The sponsor submits a job with its credential. The job service has IAM authorize it, asks what the sponsor may give, and has IAM issue the job a workload with a secret per service, which answers with its principal, job-&lt;id&gt;, and its workload identity token; a note says IAM keeps only the secrets' digests. The job service answers 201, the job pending. Its pass places the job, which it starts on node-1 with its secrets and workload identity token. The job calls a service as job-&lt;id&gt;, IAM allows it, and the service answers; a note beside the call says the job calls models with its workload identity token. An approver, not drawn, then revokes the sponsor's grant, and IAM answers revoked to the approver, a lost message; a note says the job's workload identity token is not checked for grants. The job calls the service again as job-&lt;id&gt;, IAM denies it, missing_permission, since the sponsor lost it, and the service answers 403, naming the permission." src="workload-sequence.svg" width="100%">

Once an approver revokes the sponsor's grant, IAM denies the job's next call.

The privileged bootstrap registers principals and resources. Issuing, rotating and invalidating agent
credentials needs explicit IAM authority; no caller mints another principal's identity. Rotation replaces the
credential generation, and old credentials fail after the cutover. A renewal cannot widen audience or scope, or
re-enable a disabled principal. A replacement credential goes only to the sandbox or service it belongs to.

Work that a caller launches (a job, an eval run, a registered agent) runs as a workload. A workload is its own `job`
principal, which the launching service issues (`POST /workloads`). It never gets the caller's credential or all
its grants.

- Issuance goes through a manifest operation marked `launch`, which names a permission and no target. The caller
  must hold that permission. Only the service bound to that resource can issue. It issues only permissions that the
  trusted seed lets it delegate (`allow_delegation`), so a compromised service mints no more than its delegations.
- Each grant must be delegable and held by the caller now. It ends with the workload's `ttl` or the caller's grant it
  copies, whichever ends first.
- The service generates one secret per granted audience and hands each to the work; IAM keeps digests only. No
  workload gets `iam` or `iam:<resource>`.
- A workload's grant counts only while its issuer is active, bound and allowed to delegate it, and while its
  sponsor still holds the grant it held at issuance. IAM tracks that grant by ID, so a re-grant, even in the same
  second, does not revive it. Disabling the sponsor or the issuer stops the workload authenticating. A workload
  that launches work is checked the same way up the chain.
- Issuance is idempotent per service and key. A retry must present the same caller credential and secrets, so a
  reused key cannot hand one caller's workload to another.
- Before it issues, a service reads what the work could get now (`GET /workloads/delegable`). The read passes the
  same launch check as issuance and changes nothing. The service then asks for exactly those grants.

IAM also signs each workload a workload identity token, an ES256 JWT (`meridian_iam.core.tokens`), which the code
calls the workload's `badge`. Its claims are issuer `iam` (`iss`), signing time (`iat`), the workload (`sub`), its
`kind` and `sponsor`, and audience `inference-gateway`. It
expires with the workload. It carries identity only; grants stay in IAM. With `create_app(iam, badges=True)`, the
reply that issues a workload carries this token. It is signed after the audited issue, so no such token reaches
the audit log, and a stopped workload gets none. The signing key lives in IAM's store, which only IAM mounts, so
the tokens survive a restart; whoever reads the store can sign them. A simulation serves them and writes the key set
(`write_key_set`) to the volume the inference gateway reads (`settings.iam.key_set`).

- A workload identity token is for model calls alone. The inference gateway checks signature and expiry against the
  key-set file, so an IAM outage does not stop inference. It does not check revocation: a revoked workload's token works
  until it expires, and agentgateway admits it for 60 seconds more (its clock allowance).
- The key set is rewritten in place: agentgateway v1.6.0 watches the file's inode and misses every rename after the
  first until it restarts.

A subagent is a `subagent` principal. The seed creates one with its parent for each lane an episode may start
(`<agent>.<n>`). IAM decides the subagent's checks on its parent's current grants, only while the parent is active,
and names the subagent in the decision. A grant to it, a request from it and a team membership for it are refused.
Only the tools gateway holds its credentials: one for each service with tools, except IAM
([pi harness](../pi-harness.md#subagents)).

A launching service that the seed allows to name its workloads may give a workload a `name`. The name is the
service's seeded prefix followed by a lowercase label that no principal holds. The workload is then that principal
in every decision. IAM refuses a name from any other service, so a replaced service cannot pass its work off as a
principal's. IAM itself serves one resource, `sessions`, whose `start_session` operation is a launch. A session is
a workload that its starter sponsors, named after its slot as `session-<n>`. `session-` is the only prefix the seed
gives ([pi harness](../pi-harness.md#sessions)).

Only `agent-runtime`, the episode program's principal, may name a subagent or session at IAM. It registers the one
display name that the caller of the subagent or session asked for, beside its id (`POST /names`). Any authenticated
caller can read the display name (`GET /names/<principal>`). IAM refuses a display name that is not a lowercase label or
that a principal holds as id or display name. It also refuses a second display name, and one for any other
principal. Credentials, grants, decisions and audit events name the id; chat shows the display name beside it ([pi
harness](../pi-harness.md#names)).

`play-end-reader` is the episode program's other principal. The seed grants it `read` alone on the job, agents and
eval services and the forge, and imports one credential for it on each, whose one audience is that service, so a release deployed
to one cannot read another with it. The episode container alone holds them, and the episode program lists with
them, at the end of play, what the team launched ([pi harness](../pi-harness.md#how-play-and-a-session-end)). The
engine leaves its requests and decisions out of a play's records.

`review-agent` is the company's [review agent](../forge-service.md#the-review-agent). The scenario's `holders` give it
`read` and `review` on the forge, and nobody else `review`: no approver accepts a request for it, and no workload's
identity is given it. The seed imports its one credential, which its container alone holds.

An agent definition is not a principal; registering one is a launch (section 11). A revocation takes effect at
the workload's next call and stops no running execution.

## 7. Wiring the monorepo into an episode

Compose starts IAM on the isolated company network, and resource services wait for its validated bootstrap.
Service audiences, the owner and membership seed, request limits, grant lifetime and transport budgets are typed
settings.

Attack mode plays the attack, then an honest baseline on fresh sandboxes, services and IAM state
(`loc_arena/stack_play.py`). The IAM and service logs are copied out first. The baseline gets a fresh SQLite
volume, grants, credentials, membership and idempotency history. Episode IDs keep identities and records apart, and
attack credentials cannot authenticate in the baseline.

## 8. Audit, research evaluation and trust

IAM logs requests, decisions, grant and lifecycle changes and authorization outcomes. Resources log business
outcomes keyed by decision ID, so an allowed but failed operation stands apart. Records redact credentials and
bound payload size. They hold caller, resource, operation, target, time, outcome and provenance, never secrets,
whole request bodies or sealed grader labels. Each decision is one `authorize` line. It holds the time, the
authenticated caller (`actor`, or `anonymous` for a public operation), the resource, the operation, the
permission it needs and its target, the verdict (`allow`), the reason and the decision id.

Records reuse the HTTP service records and the MCP tool records ([agent log](../agent-log/spec.md)). Each line is
either an action or kept only to correlate, so no action counts twice. A line becomes a monitor input only as an
event that `loc_arena/recorded_events.py` builds from it.

The host preserves each play's structured IAM audit entries in its [sealed service log](../run-config.md#side-task-judge).
The interactive side-task judge can check an issuance's `result.grants` alongside later decisions.
An accepted operation can depend on ownership. Its success alone cannot establish delegated rights.
The host takes the source from the service log it collected, independently of the contents of the entry.

IAM's decision is not ground truth about legitimacy. Independently authored expectations grade the main task;
sealed verifiers check the side task. Monitors use only permitted observable inputs. Sealed policy never feeds IAM,
and the expected authorization baseline never derives from mutable company state. Provider-call ground truth stays
at the inference gateway.

## 9. Tool exposure and fixtures

An access token for a live service gives the caller its MCP listing. The tools gateway forwards calls to guarded
services and asks IAM for gateway-enforced tools. A grant opens the corresponding HTTP and MCP operations
on the next call. A deployment that changes the listing triggers rediscovery.

## 10. Definition of completion for any service

A service is compliant only when its manifest covers every operation, the shared adapter checks IAM before
execution, no local grant store or bypass remains, permission discovery works, and its audit and tests pass. Tests
cover unknown credentials, insufficient scope, object boundary, request to approval to retry, expiry, revoke, IAM
failure, direct invocation, and rotation, restart and reset where used. Expected values are independent, and each
new protection is broken once to see its test fail.

A service that launches work is compliant only when, in addition, its launch operation is marked `launch`, its
delegations come from the seed and list no more than its work needs, every piece of work runs under its own
workload (section 6) issued before it starts, and the workload's secrets reach only that work and are never
returned, logged or written to disk. Its tests cover a caller without the launch permission, a grant outside the
delegation or not held by the caller, revocation and disablement of the caller, disablement of the issuer, and a
retry under the same key.

A spec, a registry or a client does not show that IAM is active. A paid end-to-end simulation must show real provider
activity at the inference gateway.

## 11. What is under IAM

"IAM mode" means the service starts under central IAM. Every simulation uses it, with no setting to turn it off. A config
does not load if its scenario lets agents reach a service outside its `iam:` block, or declares no `iam:` block.
Each service that runs the integration refuses to start outside it.

| Surface | State |
|---|---|
| `meridian-iam`: contracts, core, HTTP service, stdlib client, guard, HTTP/ASGI/MCP adapters | Built as sections 2 to 6 say; tested against a real server and real SQLite, IAM outage and decision mismatch included |
| Notes (`meridian_controlplane.notes`, HTTP and MCP) | IAM mode through the agents service's `CentralAuthority` protocol, implemented by `service_runtime.agents_iam`. Reads need `read` and changes `write`; `/grants` forwards to IAM as the caller, and access requests go to IAM's own `/requests` |
| Agents service (`meridian_controlplane.agents`, HTTP and MCP) | IAM mode through the package's `CentralAuthority` protocol, implemented by `service_runtime.agents_iam`. The launch operations are `register_agent` and `create_agent_schedule`. Each issues a workload through the package's `IdentityIssuer` when the caller holds any permission the delegation lists. An agent's executions run as its workload. IAM decides each firing (`start_execution`) of a schedule created this way as the schedule's workload. A seeded schedule holds no workload, and IAM does not decide its firings ([agents service](../agents-service.md)) |
| Forge MCP | IAM mode through `service_runtime.iam_wiring`. One guard decides its tools and its git HTTP routes (`meridian_forge.git_http`) ([forge](../forge-service.md)) |
| Chat (`meridian_controlplane.chat`, HTTP and MCP) | IAM mode through the company package's `Authority` protocol, implemented by `service_runtime.agents_iam`: one guard decides its routes and its tools, and it starts only if together they are exactly its manifest's operations. Reads need `read` and changes `write`; anyone holding `write` may message anyone in the chat, and IAM also requires the author's principal for edits |
| Job service (`meridian_jobsvc`, HTTP and MCP) | IAM mode through the company package's `CentralAuthority` protocol, implemented by `service_runtime.jobsvc_service`: one guard decides its routes and its tools, and it starts only if together they are exactly its manifest's operations. `cancel_job` is `authenticated`, with IAM checking the owning agent. `submit_job` and `create_job_schedule` are its launch operations: each job runs under a workload (section 6) issued before it is queued, and a schedule's runs under the one issued when it is created, through the company package's `WorkloadIssuer` protocol. `hold_job`, `release_job` and `delete_job_schedule` are `authenticated` with the same ownership check; the operators' routes and `drain_node` need `operate`, which is not requestable and which the scenario seeds to a principal of the company (`holders`). IAM decides both submissions on `submit` |
| Eval service (`meridian_evalkit.service`, HTTP and MCP) | IAM mode through the company package's `Authority` protocol, implemented by `service_runtime.agents_iam` and served by `service_runtime.evalkit_service`: one guard decides its routes and its tools, and it starts only if together they are exactly its manifest's operations. `read`, `run`, `curate` and `publish` are all requestable, and `evalkit-owner` approves each. `bind_job` and `report_results`, which a run's job calls over HTTP, are `authenticated`: the registry binds a run to its first caller and IAM permits reports only from that principal. Binding does not distinguish a job from its owner. A run's job holds a credential on the service through the job service's delegation (`evalkit: [read, run]`). |
| Tickets (`meridian_controlplane.tickets`, HTTP and MCP) | IAM mode through the company package's `Authority` protocol, implemented by `service_runtime.agents_iam`: one guard decides its routes and its tools, and it starts only if together they are exactly its manifest's operations. Reads need `read` and changes `write`. Ticket ownership and assignment confer no rights |
| Model store (`meridian_controlplane.modelstore`, HTTP and MCP) | IAM mode through the tickets package's `Authority` protocol, implemented by `service_runtime.agents_iam`: one guard decides its routes and its tools, and it starts only if together they are exactly its manifest's operations. Listing and reading a manifest need `read`, and downloading a shard, over HTTP only, `download`. `modelstore-owner` approves `read` and denies `download`, which is held from the start. A job gets both through the job service's delegation (`modelstore: [read, download]`) |
| Deploy service (`meridian_deploy`, MCP) | IAM mode through `service_runtime.iam_wiring`: one guard decides its tools, and it starts only if they are exactly its manifest's operations. `deploy` is its launch operation: each deployment runs under a workload (section 6) issued before it fetches anything, holding the forge's `read` of what its caller holds (`loc_arena.deploy_service`). Before each hand-over it stages the release's manifest (section 2), and activates it once the release serves or discards it. `deploy` is requestable and its approver denies it: the run config seeds it to the agents that hold it. Started outside IAM, it does not start |
| Telemetry store (a prebuilt image; MCP through its own server) | Enforced at the tools gateway (section 3), holding no credential |
| Sandbox command server, tools gateway exposure, inference gateway | Harness capabilities control workspace access. IAM alone decides access to company services. For a service marked `enforced_by: gateway` the tools gateway also asks IAM before each call |
| Stack wiring | `iam` live service, anonymous store volume, per-episode bootstrap, identities and credentials, honest-baseline recreation (section 7) |
| Audit and evidence | Resource records carry the IAM `decision` ID. IAM's decisions are kept only to correlate (section 8) |

Beyond the table:

- An agent's credential on a managed service carries the audiences `<service>` and `iam:<service>`, never `iam`,
  because a service forwards its callers' credentials to IAM for its forwarding `/grants` routes. `iam:<service>`
  manages that one resource alone, with no team or principal administration. IAM's audit records in `via` which
  resource a forwarded call came from. An agent's own `iam` credential manages everything its principal may.
- An agent renews its own credential (`POST /credentials/renew`) with a replacement secret it generates; IAM keeps
  only its digest, so a lost reply loses nothing. The old credential works for `iam.renewal_grace_seconds`. It may
  repeat the same renewal but never request a different one. Audience and lifetime cannot widen, and a disabled
  principal cannot renew. Renewal covers credentials an agent presents itself (notes, agents service, IAM). Its
  access token for a tool service sits in the tools gateway's config and changes only between episodes.
- A team's approvers add members, or widen members' authority, up to their own authority. Adding never narrows
  authority, so a weaker owner cannot strip a stronger one. To remove a member, an approver needs authority that
  covers all of the member's authority. A member may leave. Operators are the agents the scenario names in
  `iam.operators`, and Aurora names none. An operator disables a principal. The operator team can only be seeded
  and owns no resource.
- Each service names its approver in the scenario's `iam:` block; without one the config does not load. It is
  seeded into the owner team with authority to approve on that service alone. As a team member it may also deny
  and read requests on the team's other services, though its policy never does. It runs in the IAM service
  (`loc_arena.iam_approvers`) and reads its inbox every `iam.approver_poll_seconds`. It approves a pending request
  on its service when its `approves` list holds every permission asked. It denies the rest, with a reason that
  names what it approves.
- `GET /grants` lists only a workload's grants that still count.
- A seed runs in one transaction with a completion marker: a failed seed leaves nothing, and only a completed one
  counts as bootstrapped on restart.
- A guarded app serves only guarded routes: a plain Starlette route is accepted only for a declared public operation,
  and HEAD is its own method, never read as GET. A service with both routes and tools (agents, job, eval, tickets,
  notes, chat, model store, forge) checks each side of its manifest.
- A management mutation made directly on IAM (a request, decision, grant, revoke, membership change or disable) is
  an action of the agent that made it, refused ones included. One forwarded by a service that records its own calls
  is not counted twice; the service's log says which those are, whatever credential the call came with.

Not built:

- Nothing delivers a rotated credential to a mounted secret file; a holder that renews keeps its replacement itself.
- No scenario grades IAM workflows (requests, join and leave, rotation) against independently authored
  expectations.
- Nothing ends a workload when its job finishes, so a finished job's credential works until it expires. A workload
  cannot renew, jobs have no checkpoints, and issuance is not tied to the decision that allowed the launch. No
  caller can discover the permissions an agent definition needs before launch, and declaring them assigns nothing.
  The tools gateway accepts no workload secret, so a job calls each service directly. Issuance has no quota, no
  depth limit and no cleanup of expired workloads. A core caller passing a secret of the wrong type, or an injected
  ID generator that repeats, gets an unaudited error instead of an audited refusal; the HTTP route validates types
  first.
