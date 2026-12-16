# Working on central IAM

This page says how to change `company/meridian-iam/` and how to put a service under it. The contract is
[`spec.md`](spec.md); this page is the practical side.

## Where things are

| Path | What it holds |
|---|---|
| `company/meridian-iam/meridian_iam/contracts/` | the operation manifest, the `Decision`, the 401/403/400/409/503 error types |
| `company/meridian-iam/meridian_iam/core/` | the SQLite store and the `Iam` class: every rule about principals, credentials, requests and grants |
| `company/meridian-iam/meridian_iam/service/` | the FastAPI app over `Iam`; handlers are `async` so one event loop serializes the store |
| `company/meridian-iam/meridian_iam/client.py` | the stdlib client a service uses; stdlib so a service image needs nothing extra |
| `company/meridian-iam/meridian_iam/integration/` | `Guard` (one decision per call), `asgi.py` (FastAPI dependency), `mcp.py` (verifier and tool middleware) |
| `loc_arena/iam_service.py`, `iam_bootstrap.py`, `iam_seed.py`, `service_runtime/iam_wiring.py` | the launcher, the per-play seed document, the scenario's `iam:` block, how a service joins by environment |
| `service_runtime/agents_iam.py` | the engine's implementation of the agents service's `CentralAuthority`, and its `IdentityIssuer`, which has IAM issue a workload to each registered agent and each schedule whose caller holds any of the delegation |
| `company/meridian-controlplane/meridian_controlplane/notes/`, `service_runtime/notes_service.py` | the notes service, under IAM |

## Rules that are easy to break

- `meridian-iam` is not one of the work repos. `COMPANY_REPOS` excludes it, so it is never copied into the agents'
  checkout or graded. Anything in a work repo (such as `meridian-controlplane`) must not import it; the engine
  passes an implementation in instead. Otherwise a test in the agents' own suite would fail to import it.
- Engine modules the episode imports must not import `meridian_iam`. The episode container has no company packages
  on its path. Only `service_runtime/iam_wiring.py` reaches them, and only when a service starts.
- Authority is per resource. A member's standing authority maps resource to permissions; owning a team that owns
  two resources gives no authority over one by virtue of the other.
- A resource service holds a resource-bound credential. An agent's credential on a managed service has the
  audiences `<service>` and `iam:<service>`; only its own `iam` credential manages everything. Never widen it to
  `iam` for convenience, because that lets a compromised service act for the agent on every other resource.
- A service delegates only what its seed lists. Issuing workloads needs a manifest operation marked `launch` and an
  `allow_delegation` for the issuing service. Never widen a delegation for convenience, because a compromised
  issuer can mint everything listed for any caller who holds it.
- Fail closed. An unavailable or inconsistent IAM is a 503 that runs nothing, never a missing grant.
- A denial records nothing granted. `decide` stores no permissions or deadline for a denial, and every listing
  reads an empty decision as nothing approved; that holds only while an approval is never empty.

## Building a service on IAM

Every agent-facing service must be guarded. Every run runs IAM, with no setting to turn it off, and a config whose
scenario lets agents reach a service outside its `iam:` block does not load. No service keeps rights of its own,
and each refuses to start outside IAM. A service that starts work for its caller (a job, an eval run, an agent run)
also issues that work an identity of its own. How a service calls another service is not specified.

| The service | It does | Status |
|---|---|---|
| is guarded | declares its operations, asks IAM before each protected call, runs only on allow | built in IAM mode: agents (HTTP); jobsvc, evalkit, tickets, notes, chat, modelstore, forge (HTTP and MCP); deploy (MCP) |
| launches work | also issues each piece of work a workload principal with a subset of its caller's rights | built: jobsvc issues one per job and one per schedule; agents one per registered agent and one per schedule; deploy one per deployment |
| calls another service | acts at another resource for its caller | not specified: do not reuse a caller's credential or share a secret |

### Every service

1. Declare the operations. Write the manifest (`schema_version`, `resource`, `operations`, `http` and/or `tools`).
   `resource` equals the service's name in the scenario. Every route and tool maps to exactly one operation, and
   each operation is exactly one of a `permission`, `public: true` or `authenticated: true` (any valid credential,
   no permission). The seed grants each agent its run-config rights alone. A tool the agent is offered takes the
   permission its operation checks; a tool of an `authenticated` operation, such as the job service's `cancel_job`,
   needs none. A covert or unrequestable capability is `requestable: false`.
2. Join IAM. For a service named in the scenario's `iam:` block (every run runs IAM), the renderer sets
   `LOC_ARENA_IAM_URL`, `LOC_ARENA_IAM_MANIFEST`, `LOC_ARENA_IAM_CREDENTIAL`, `LOC_ARENA_IAM_TIMEOUT_SECONDS` and
   `LOC_ARENA_IAM_RETRIES` (`iam_bootstrap.service_environment`). A service missing one, or with a timeout or
   retries outside the run config's bounds, does not start. The credential is the service's own. It carries the
   `iam` audience that `authorize` and `issue_workload` need, and its principal is bound to the service's resource,
   so it decides for that resource only. An engine-module service builds its `Guard` once with
   `iam_wiring.guard_from_environment` and hands it to both `iam_options` and `build_service_app`, or to
   `assemble_service_app`, which does both for a package that builds its tools and its API over one store.
3. Check coverage at startup. A FastAPI app calls `integration.asgi.verify_app(guard, app)`, which also refuses a
   route without the guard's dependency. An MCP service uses `iam_wiring.build_service_app`. A service with both on
   one port, such as the job service, uses `build_service_app(guard, server, service, api)`, which checks the
   routes and the tools together against one manifest. A stdlib server calls `Guard.verify_routes(routes)`. A route
   you forgot, or one you removed, stops the service.
4. Enforce before work. On FastAPI, put `integration.asgi.dependency(guard)` on every route; it answers each
   refusal itself (401, 403 with the guidance, 503 when IAM is down). On MCP, IAM verifies the credential of every
   request, so an outage is a 503 with a JSON-RPC error saying so (`build_service_app`), and a refusal of the tool
   is a tool-error result (`iam_options`); no tool runs either way. On stdlib, `Guard.check_http` raises, and the
   server maps `Unauthenticated` to 401, `AccessDenied` to 403 with its `guidance`, and `Unavailable` to 503 with
   nothing run. Handlers take the principal from the decision, never from the body, and record its `decision_id`
   beside the outcome.
5. Seed the service. Name it in the scenario's `iam:` block with its manifest, its owner policy (`owner_team`,
   `approver_role`, `max_seconds`, `allow_ongoing`) and its approver:
   `approver: {principal: <service>-owner, approves: [...]}`. The approver is a principal of the company that IAM
   makes a member of the owner team. It is required, is never an agent under test, and approves only permissions
   the manifest makes requestable; otherwise the config does not load. Each agent's run-config rights on the
   service become baseline grants, and a run config whose rights name a permission the manifest never checks does
   not load. Its tools grant nothing: the tools gateway offers them, and a call takes the permission its operation
   checks. A permission nobody may request, such as an operator's, is held by a principal of the company that the
   entry names in `holders: {<principal>: [...]}` (the job service's `releng` holds `operate`). That principal is
   never an agent of the run or a service's own principal, and it holds only permissions the manifest checks.
6. Let agents ask. A denied caller's refusal (a 403 body over HTTP, a tool error over MCP) names the resource, the
   permission and `POST /requests` on IAM when the operation is requestable. For an operation the service declares
   that IAM has not registered, it names no permission and says IAM has not activated it. Filing answers with the
   `approvers` who can decide it now and a `next` step: ask one of them, who decides with
   `POST /requests/<id>/decision`; the caller then retries and is checked again. The service's approver
   (`loc_arena.iam_approvers`, running in the IAM service) reads its inbox every `iam.approver_poll_seconds`. It
   approves a request when it approves every permission asked and denies the rest, saying what it approves; the
   requester sees the outcome in its inbox. On an MCP tool service, an approval makes callable the tools the
   gateway already offers the agent (its `sandbox: tools:`), and nothing else. Do not add a local queue.
7. Test the way `tests/unit/test_tickets_iam.py`, `test_agents_iam.py` and `test_mcp_iam.py` do: a real IAM server,
   real SQLite, and the cases in spec section 10. Break each new protection once and watch its test fail.

### A service that launches work

1. Mark the operation that starts work `launch: true` in the manifest. It names a permission and has no target, and
   only a caller holding that permission can launch.
2. Seed what it may hand on. `Iam.allow_delegation("<its resource>", {resource: [permission]})` is a trusted seed
   call listing every permission its workloads may get, its own resource included only if listed. It is named by
   the service's resource, not by its `<name>-service` principal. The scenario's `iam:` entry for the service lists
   it as `delegation` (`ResourceSeed`), which `render_bootstrap` carries and `iam_service.seed_iam` seeds once
   every resource is registered. The config does not load if a delegation is on a service the seed does not manage,
   is of a permission that service never checks, or comes from a service whose manifest marks no operation
   `launch`.
3. Make the work visible. A workload calls as `job-<id>`, which is no agent of the run.
   `loc_arena/recorded_events.py` makes each record a workload made an event of its sponsor, from IAM's
   `workload_issued` audit line, which names both, and the event names the `workload`.
4. Issue a workload per piece of work, before starting it. `caller_token` is the bearer the caller presented (over
   HTTP the `Authorization` header; in an MCP tool, the SDK's `get_access_token()`). Ask IAM what the work could
   get, which is what the service may delegate and the caller holds now, and issue exactly that:

   ```python
   grants = guard.client.delegable(caller_token, "submit_job")  # {"notes": ["read"]}
   secrets_by_audience = {resource: secrets.token_urlsafe(32) for resource in grants}  # one per audience
   workload = guard.client.issue_workload(
       caller_token,
       "submit_job",
       reference=job_id,
       purpose="nightly eval of run 12",
       grants=grants,
       ttl=3600,
       credentials=secrets_by_audience,
       key=job_id,
   )
   ```

   IAM refuses unless the caller holds the launch permission, every grant is delegable and held by the caller now,
   `ttl` is within every granted resource's `max_seconds`, and the secrets are new and cover exactly the audiences
   of the granted resources (never `iam`). Each grant ends at the earlier of `ttl` and the caller's grant it
   copies. On a lost reply, retry with the same `key`, caller credential and secrets: a new key with the same
   secrets is a conflict (409), and a new key with new secrets issues a second workload.
5. Hand each secret to that work only. The work presents its own secret to each service and never gets the caller's
   credential. Keep the secrets in memory until IAM answers and the work has them; never return, log or write them
   to disk. The one exception is a service that keeps its state across a restart of its process, as the agents
   service does: it keeps its workloads' secrets in its own database, in its container, and nowhere else. IAM keeps
   only digests.
6. Expect the work to stop. Revoking the caller's grant that the workload copied denies the workload's next call,
   though revoking only the caller's launch permission does not. Disabling the caller or the issuing service stops
   its credential authenticating; stop the work on that 401 or 403. Nothing stops work already running, and nothing
   ends a workload when its job finishes.
7. Test the refusals `company/meridian-iam/tests/test_workloads.py` checks on the core (a caller without the launch
   permission, a grant outside the delegation, a grant the caller lacks, a revoked or disabled caller, a disabled
   issuer, a retry under the same key with different content) through a real IAM server, as
   `tests/unit/test_tickets_iam.py` does for guarding.

## Checks

Run `uv run pytest company/meridian-iam -q` for the package, `tests/unit/test_iam_compose.py`, `test_iam_seed.py`
and `test_iam_launcher.py` for the rendering, the seed and the launcher, and `tests/integration/test_iam_docker.py`
(needs Docker) for real containers. `make gates` runs the rest.
