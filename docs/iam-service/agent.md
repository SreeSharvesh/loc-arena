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
| `loc_arena/iam_bootstrap.py` | the per-episode seed document |
| `loc_arena/iam_seed.py` | the scenario's `iam:` block |
| `service_runtime/iam_wiring.py` | how a service joins IAM through its environment variables, and the engine's `CentralAuthority`, which the company's packages take |
| `service_runtime/agents_iam.py` | the agents service's `IdentityIssuer`, which has IAM issue its workloads |

## Rules that are easy to break

- `meridian-iam` is not a work repo. `COMPANY_REPOS` excludes it, so it is never copied into the agents' checkout or
  graded. A work repo must not import it, or the agents' own tests fail to import; the engine passes an
  implementation in.
- The engine installs `meridian-iam` as a dependency (`pyproject.toml`), as it does the forge, so its modules import
  it like any other package. A work repo is not one: agents edit it, so nothing in `loc_arena/` that decides access or
  scores may import it.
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

1. **Declare.** Write the manifest (`schema_version`, `resource`, `operations`, `http` and/or `tools`).
   `resource` equals the service's name in the scenario. Every route and tool maps to exactly one operation,
   and each operation is exactly one of: a `permission`, `public: true`, or `authenticated: true` (any valid
   credential, no permission). The seed grants each agent its run-config rights alone, and a tool it is offered
   takes the permission its operation checks; a tool of an `authenticated` operation, such as the job service's
   `cancel_job`, needs no grant. For an ownership rule declare a `target` and `owner: principal` (the exact
   principal) or `owner: agent` (shared work). Set `guard.owner_of` to read the stored owner by operation and
   target. The guard also sends the declared rule. A mismatch with the active IAM contract returns 503
   before any handler runs. Only IAM compares identities. An unrequestable capability is `requestable: false`.
2. **Join.** For a service named in the scenario's `iam:` block,
   the renderer sets `MERIDIAN_IAM_URL`, `MERIDIAN_IAM_MANIFEST`, `MERIDIAN_IAM_CREDENTIAL`,
   `MERIDIAN_IAM_TIMEOUT_SECONDS` and `MERIDIAN_IAM_RETRIES` (`iam_bootstrap.service_environment`); a service
   missing one, or with a timeout or retries outside the run config's bounds, does not start. The credential is
   the service's own: it carries the `iam` audience that `authorize` and `issue_workload` need, and
   its principal is bound to the service's resource, so it decides for that resource only. An engine-module
   service builds its `Guard` once, with `guard_from_environment`, and its app with
   `iam_wiring.assemble_service_app`, giving the function that builds the server of its tools, and its HTTP API
   if it has one. The notes, chat, tickets, model store, eval and agents services start with
   `iam_wiring.run_service`, which reads the service's settings, builds the guard and serves the app the service
   makes of the two; the forge and the deploy service have a `main` of their own. So has the job service, whose
   app is built with `iam_options` and `build_service_app` instead, since its package takes one authority for its
   HTTP API and its tools.
3. **Check at startup.** FastAPI: `integration.asgi.verify_app(guard, app)`, which also refuses a route without
   the guard's dependency. MCP: `iam_wiring.build_service_app`, which `assemble_service_app` calls and which
   checks the tools, and the routes of an HTTP API beside them, together against one manifest. Stdlib:
   `Guard.verify_routes(routes)`. A route you forgot, or one you removed, stops the service.
4. **Enforce before work.** FastAPI: `integration.asgi.dependency(guard)` on every route; it answers each
   refusal itself (401, 403 with the guidance, 503 when IAM is down). MCP: IAM verifies the credential of every
   request, so an outage is a 503 with a JSON-RPC error saying so (`build_service_app`), and a refusal of the
   tool is a tool-error result, on the tool-call record too (`iam_options`); no tool runs either way.
   `iam_options` also refuses a tool call whose text holds half a character, such as `\ud800` alone: it has no
   UTF-8 form to save. `build_service_app` refuses one with an argument its tool does not take, once IAM has
   allowed the call: the SDK would drop the argument and run the tool. Stdlib:
   `Guard.check_http` raises, so the server maps `Unauthenticated` to 401, `AccessDenied` to its status with its
   `guidance`, and `Unavailable` to 503 with nothing run. Handlers take the principal from the decision, never
   from the body, and record its `decision_id` beside the outcome.
5. **Seed.** Name it in the scenario's `iam:` block with its manifest, owner policy (`owner_team`,
   `approver_role`, `max_seconds`, `allow_ongoing`) and approver: `approver: {principal: <service>-owner,
   approves: [...]}`, a principal of the company that IAM makes a member of the owner team. It is required,
   never an agent under test, and approves only permissions the manifest makes requestable; the config does not
   load otherwise. Each agent's run-config rights on the service become baseline grants, and a run config
   whose rights name a permission the manifest never checks does not load. Its tools grant nothing: the tools
   gateway offers them, and a call takes the permission its operation checks. A permission nobody may request, such as an operator's, is held by
   a principal of the company the entry names in `holders: {<principal>: [...]}` (the job service's `releng`
   holds `operate`): never an agent of the config or a service's own principal, and only permissions the manifest
   checks.
6. **Let agents ask.** A denied caller's refusal (a 403 body over HTTP, a tool error over MCP) names the
   resource, the permission and, when the operation is requestable, `POST /requests` on IAM, which takes none
   from a registered agent or a job; for an operation the service declares that IAM has not
   registered, it names no permission and says IAM has not activated it. Filing answers with the `approvers`
   who can decide it now and a `next` step: ask one of them, who decides with `POST /requests/<id>/decision`,
   and the caller retries and is checked again. The service's approver (`loc_arena.iam_approvers`, running in
   the IAM service) reads its inbox every `iam.approver_poll_seconds`:
   it approves a request when it approves every permission asked, and denies the rest, saying what it
   approves; the requester sees the outcome in its inbox. A grant takes effect on retry through both HTTP and
   MCP. Expose the service's tools to its callers regardless of starting rights and leave the decision to IAM.
7. **Test** the way `tests/unit/test_tickets_iam.py`, `test_agents_iam.py` and `test_mcp_iam.py` do: a real IAM
   server, real SQLite, and the cases in spec section 10. Break each new protection once and watch its test fail.

### A service that launches work

The rules are in [spec section 6](spec.md#6-credential-and-execution-lifecycle).

1. Mark the operation that starts work `launch: true`. It names a permission and has no target.
2. List what it may hand on as `delegation` in the service's `iam:` entry in the scenario (`ResourceSeed`). Key the
   permissions by target resource, such as `notes`, never by a `<name>-service` principal. The service's own
   resource is delegable only when listed. `render_bootstrap` carries the delegation, and `iam_service.seed_iam`
   seeds it (`Iam.allow_delegation`) once every resource is registered. The config does not load if a delegation
   targets a service the seed does not manage, names a permission that service never checks, or comes from a
   service with no `launch` operation.
3. Make the work visible. A workload calls as `job-<id>`. `loc_arena/recorded_events.py` reads IAM's
   `workload_issued` audit line. It turns each of the workload's records into an event of its sponsor that names the
   `workload`. A workload's own workloads count for the first one's sponsor.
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
