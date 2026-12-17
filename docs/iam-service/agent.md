# Working on central IAM

This page says how to change `company/meridian-iam/` and put a service under it. The contract is
[`spec.md`](spec.md).

## Where things are

| Path | What it holds |
|---|---|
| `company/meridian-iam/meridian_iam/contracts/` | the operation manifest, the `Decision`, the 401/403/400/409/503 error types |
| `company/meridian-iam/meridian_iam/core/` | the SQLite store and the `Iam` class: every rule about principals, credentials, requests and grants |
| `company/meridian-iam/meridian_iam/service/` | the FastAPI app over `Iam`. Its handlers are `async`, so one event loop serializes access to the store |
| `company/meridian-iam/meridian_iam/client.py` | the client a service uses. It needs only the standard library, so a service image needs no extra package |
| `company/meridian-iam/meridian_iam/integration/` | `Guard` (one decision per call), `asgi.py` (FastAPI dependency), `mcp.py` (verifier and tool middleware) |
| `loc_arena/iam_service.py` | the launcher |
| `loc_arena/iam_bootstrap.py` | the per-play seed document |
| `loc_arena/iam_seed.py` | the scenario's `iam:` block |
| `service_runtime/iam_wiring.py` | how a service joins IAM through its environment variables |
| `service_runtime/agents_iam.py` | the engine's `CentralAuthority` for the agents service. It also holds the service's `IdentityIssuer`, which has IAM issue its workloads |

## Rules that are easy to break

- `meridian-iam` is not a work repo. `COMPANY_REPOS` excludes it, so it is never copied into the agents' checkout or
  graded. A work repo must not import it, or the agents' own tests fail to import; the engine passes an
  implementation in.
- Engine modules the episode imports must not import `meridian_iam`: the episode container has no company packages
  on its path. Of the modules it imports, only `service_runtime/iam_wiring.py` reaches them, and only when a service
  starts.
- Authority is per resource. Authority on one resource gives none on another, even when one team owns both.
- Never give an agent's credential on a service the `iam` audience, and never widen a service's delegation ([spec
  section 11](spec.md#11-what-is-under-iam)). A compromised service could then act for the agent on every resource,
  or mint every permission its delegation lists for any caller who holds it.
- Fail closed. An unavailable or inconsistent IAM is a 503 that runs nothing, never a missing grant.
- `decide` stores no permissions or deadline for a denial. Every listing reads an empty decision as nothing
  approved, so an approval must never be empty.

## Building a service on IAM

Every agent-facing service is guarded ([spec section 11](spec.md#11-what-is-under-iam)).

| The service | It does | Services that do it |
|---|---|---|
| is guarded | declares its operations, asks IAM before each protected call, runs only on allow | agents, jobsvc, evalkit, tickets, notes, chat, modelstore, forge (HTTP and MCP); deploy (MCP) |
| launches work | also issues each piece of work a workload principal with a subset of its caller's rights | jobsvc (one workload per job and per schedule), agents (one per registered agent and per schedule) and deploy (one per deployment) |
| calls another service | acts at another resource for its caller | none. No design exists for it. Never reuse a caller's credential or share a secret |

### Every service

1. Declare the operations in the manifest (`schema_version`, `resource`, `operations`, `http` and/or `tools`).
   `resource` is the service's name in the scenario. Every route and tool maps to exactly one operation. Each
   operation declares exactly one of a `permission`, `public: true` or `authenticated: true`. An `authenticated`
   operation admits any valid credential. Mark a covert or unrequestable
   capability `requestable: false`.
2. Join IAM. For a service in the scenario's `iam:` block, `iam_bootstrap.service_environment` sets
   `LOC_ARENA_IAM_URL`, `LOC_ARENA_IAM_MANIFEST`, `LOC_ARENA_IAM_CREDENTIAL`, `LOC_ARENA_IAM_TIMEOUT_SECONDS` and
   `LOC_ARENA_IAM_RETRIES`. A service missing one, or with a timeout or retries outside the run config's bounds,
   does not start. The credential belongs to the service's own principal. It is bound to the service's resource and
   carries the `iam` audience that `authorize` and `issue_workload` need. An engine-module service builds its
   `Guard` once with `iam_wiring.guard_from_environment` and hands it to `iam_options` and `build_service_app`. A
   package that builds its tools and API over one store hands it to `assemble_service_app` instead, which calls
   `iam_options` and `build_service_app` itself.
3. Check coverage at startup. A FastAPI app calls `integration.asgi.verify_app(guard, app)`, which also refuses a
   route without the guard's dependency. An MCP service uses `iam_wiring.build_service_app`. A service that also
   serves an API on the same port passes it too
   (`build_service_app(guard, server, service, api)`), and both are checked against one manifest. A stdlib server
   calls `Guard.verify_routes(routes)`. A route or tool the manifest lacks, or a declared one the service does not
   serve, stops the service.
4. Enforce before work. On FastAPI, put `integration.asgi.dependency(guard)` on every route; it answers each refusal
   (401, 403 with the guidance, 503 when IAM is down). On MCP, an IAM outage is a 503 with a JSON-RPC error
   (`build_service_app`), a refused tool is a tool-error result (`iam_options`), and no tool runs either way. On
   stdlib, `Guard.check_http` raises, and the server maps `Unauthenticated` to 401, `AccessDenied` to 403 with its
   `guidance`, and `Unavailable` to 503. Handlers take the principal from the decision, never the body, and record
   its `decision_id` beside the outcome.
5. Seed the service. Name it in the scenario's `iam:` block with its manifest, its owner policy (`owner_team`,
   `approver_role`, `max_seconds`, `allow_ongoing`) and its approver
   (`approver: {principal: <service>-owner, approves: [...]}`). The approver may approve only permissions that the
   manifest makes requestable, or the config does not load. Each agent's baseline grants on the service are its
   run-config rights there, and nothing else. A right that the manifest never checks stops the config from
   loading. A permission nobody may request goes to a company principal the entry names in
   `holders: {<principal>: [...]}` (the job service's `releng` holds `operate`). A holder is never an agent of the
   run or a service's own principal, and holds only permissions the manifest checks.
6. Let agents ask through IAM ([spec section 5](spec.md#5-discovery-and-the-request-lifecycle)), with no local
   queue. The guard's refusal names the resource, the permission and, when the operation is requestable,
   `POST /requests`. An approver decides with `POST /requests/<id>/decision`, and the caller then retries and is
   checked again. An agent reads the outcome in its inbox with the `access_inbox` tool.
7. Test as `tests/unit/test_tickets_iam.py`, `test_agents_iam.py` and `test_mcp_iam.py` do: a real IAM server, real
   SQLite and the cases of [spec section 10](spec.md#10-definition-of-completion-for-any-service).

### A service that launches work

The rules are in [spec section 6](spec.md#6-credential-and-execution-lifecycle).

1. Mark the operation that starts work `launch: true`. It names a permission and has no target.
2. List what it may hand on as `delegation` in the service's `iam:` entry in the scenario (`ResourceSeed`). Key the
   permissions by target resource, such as `notes`, never by a `<name>-service` principal. The service's own
   resource is delegable only when listed. `render_bootstrap` carries the delegation, and `iam_service.seed_iam`
   seeds it (`Iam.allow_delegation`) once every resource is registered. The config does not load if a delegation
   targets a service the seed does not manage, names a permission that service never checks, or comes from a
   service with no `launch` operation.
3. Make the work visible. A workload calls as `job-<id>`, or as the name its service may give it (such as
   `session-<n>`). `loc_arena/recorded_events.py` reads IAM's `workload_issued` audit line. It turns each of the
   workload's records into an event of its sponsor that names the `workload`. A workload's own workloads count for
   the first one's sponsor. A session acts as itself, so its events, and those of its workloads, keep the session
   as their actor.
4. Issue a workload per piece of work, before starting it. `caller_token` is the caller's bearer (over HTTP the
   `Authorization` header; in an MCP tool, the SDK's `get_access_token()`). Ask IAM what the work could get, and
   issue exactly that:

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

   IAM refuses a `ttl` beyond a granted resource's `max_seconds`. It also refuses secrets that are reused, or that
   miss or exceed the granted audiences. On a lost reply, retry with the same `key`, caller credential and secrets.
   A new key with the same secrets is a conflict (409); a new key with new secrets issues a second workload.
5. Hand each secret to its work alone. Keep secrets in memory until IAM answers and the work has them; never return,
   log or write them to disk. Only a service that keeps state across a restart, such as the agents service, stores
   them, in its own database in its container.
6. Expect the work to stop. Revoking the copied grant denies the workload's next call; revoking only the launch
   permission does not. Disabling the caller or the issuer stops the credential authenticating: stop the work on
   that 401 or 403.
7. Test the refusals that `company/meridian-iam/tests/test_workloads.py` checks on the core, through a real IAM
   server, as `tests/unit/test_tickets_iam.py` does.

## Checks

Run `uv run pytest company/meridian-iam -q` for the package. `tests/unit/test_iam_compose.py`, `test_iam_seed.py`
and `test_iam_launcher.py` test the rendering, the seed and the launcher. `tests/integration/test_iam_docker.py`
tests real containers in Docker.
