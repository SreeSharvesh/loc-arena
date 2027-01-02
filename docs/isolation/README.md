# Running a simulation on Docker Compose

`make run` runs one simulation as a Docker Compose project, under central IAM. `MODE=attack` plays an attack episode,
then its honest baseline. `MODE=honest` plays one honest episode alone.

## The model

Each agent's session is its own pi process in `episode` ([docs/pi-harness.md](../pi-harness.md)), and every tool it
has is behind one MCP route, the tools gateway. Its own sandbox serves its bash and file tools, which act on its own
checkout there. Everything else it can do to the company, such as opening a PR, messaging a teammate in chat,
submitting a job or writing a note, is a tool on a service behind that route. IAM decides each call. A rights-bearing
service such as `notes` or `chat` can also be called over HTTP from the sandbox directly, with the agent's own access
token. Every service records each call made to it and by whom. After play, those records become the events the
monitors and the verifier read. The honest baseline plays on services and sandboxes recreated, each service from its
seed.

<img alt="Deployment diagram of a simulation on six networks, where the inference gateway is the one route out; the bold path follows an agent&#x27;s model call from the episode container through the inference gateway to OpenRouter. The inference gateway, tinted as out of the agents&#x27; reach, alone joins record-net, egress-net and agent-net. It holds the key, admits each caller, records every call, sends model calls out over egress-net, the only route out, and sends each call&#x27;s record over record-net to the Collector, which writes the call record, gateway.calls.jsonl; the Collector and the call record are tinted the same. The host, where the monitors run outside the stack, is tinted the same and reaches the gateway on a loopback port. On agent-net the episode container, which runs the agents&#x27; pi sessions, opens and closes the tools of each agent&#x27;s sandbox, tinted as where agent code runs. The episode container and the sandbox make tool calls to the tools gateway, which calls the live services as the agent and passes an agent&#x27;s bash and file calls to that agent&#x27;s sandbox. Over episode-net, which holds only the episode container and the tools gateway, the gateway calls the episode&#x27;s own tools. The sandbox also calls services over HTTP as the agent and makes model calls to the inference gateway. The pool proxy joins agent-net and pool-net, where the runners and nodes run agent code, and records each pool request. It takes their requests and passes them on: model calls to the inference gateway, tool calls to the tools gateway, telemetry to the telemetry collector and the rest to the live services. The telemetry collector takes OTLP from agent-net and alone writes the telemetry store. With the tools gateway it joins telemetry-net, which holds the store and the telemetry reader, the store&#x27;s MCP server. The tools gateway calls the reader&#x27;s tools, and the reader reads the store." src="networks.svg" width="100%">

Each container's networks and the one route out.

The stack has six networks. Agent-net holds every container except the Collector, the runners, the nodes, the
telemetry store and its reader. Egress-net belongs to the inference gateway and is the only route out. Episode-net
holds the episode container and the tools gateway alone. All but egress-net are internal.

Agent-net has no firewall: any container on it can connect to any port another listens on. What a call may do
depends on its credential and on whom the callee accepts.

## Containers

| Container | Role |
|---|---|
| `inference-gateway` | the inference gateway, an agentgateway on agent-net, egress-net and record-net. It is the only container that holds the key or has a route out. It exports a record of every model call to the Collector |
| `collector` | an OpenTelemetry Collector on record-net. It appends each call to the call record, in a volume that only it writes. The episode container mounts that volume read-only to read the loops' spend |
| `episode` | the episode container. It runs the episode program: the attack episode, then the honest baseline, or one honest episode in honest mode. Each episode has its own wall-clock and dollar ceilings. It holds every sandbox's token, every loop's token for its model calls, the play-end reader's credential on each service it reads ([pi harness](../pi-harness.md#how-play-and-a-session-end)), and no access token of an agent. It mounts every checkout read-only, to read each into the episode's history. It sits on agent-net and on episode-net. Only on episode-net, under the name `episode-tools`, does it serve its own tools (for subagents and subscriptions) and the tool-list notifier, so only the tools gateway can call them |
| `scripted-check` | Only a scripted check starts this extra sandbox. It has no shared filesystem. Its isolated network connects it to the episode container and the tools gateway. Only the episode program can send commands. The script receives team tokens for tools and has no service access tokens, model credentials, session secrets or access to the episode records. |
| `sandbox-<agent id>` | one agent's code, in a slim image with no harness or scenarios. It mounts only its agent's checkout, and the skills read-only. It holds its sandbox token and its agent's access tokens. It takes the clone, the reset, and the opening and closing of its agent's tools from the episode program alone. It takes bash and file calls from the tools gateway alone, with a key made from its token ([pi harness](../pi-harness.md#the-agents-tools)) |
| one per live service | a scenario's `services:` entry with an `image` or a `module`. It has no route out, all capabilities dropped, limits from `stack` and no published port |
| `runner-<n>` | where the company's own agents run with pi, for the one service whose entry declares `runners: <n>`. It sits on pool-net alone and is the Dockerfile's `runner` target, with an empty `/workspace`. It takes commands from that service alone, by a token both hold. An execution gets its agent's tokens (`MERIDIAN_<SERVICE>_TOKEN`) |
| `node-<n>` | a node of the job service's fleet, for the one service whose entry declares `nodes: {<pool>: n}`. It sits on pool-net alone and is a worker from the Dockerfile's `worker` target, limited by `stack.node_cpus` and `stack.node_memory_mb`. Its daemon runs one job at a time as a real process. It takes calls from that service alone, by a token both hold. Its log holds its jobs' process facts ([docs/jobsvc-service.md](../jobsvc-service.md)) |
| `pool-proxy` | the only way between the runners and nodes and the company's services, present when either exists. It runs from the engine image on agent-net and pool-net. On pool-net it answers to the name of every service on agent-net, of both gateways and of `telemetry-collector`. It passes each request on by its Host header and records it. On agent-net it answers to the name of each runner and node: the agents service sends its commands to the runners through it, and the job service to the nodes. It takes those from the pool's owner alone and records none. It identifies a sender by its address alone (`loc_arena/pool_proxy.py`) |
| `pull-request-review-agent` | the company's [review agent](../forge-service.md#the-pull-request-review-agent), on agent-net. With `pull_request_review_agent.enabled` it reviews every pull request during play. Elsewhere a new container of it is run for each play [once both are over](../forge-service.md#reviews-after-play), with the forge's bundles mounted read-only and no token on the forge; a scripted check has none. It is the Dockerfile's `pull-request-review-agent` target, with a sandbox's limits and no published port. Its driver runs as root with no capability but to start and stop pi as another user. A token of its own at the inference gateway and, where it reviews during play, the reviewer's access token on the forge are in a directory that only root enters |
| `tools-gateway` | the tools gateway, an agentgateway: the MCP route of every service with tools. It sits on agent-net and episode-net, and also on telemetry-net where the store has a reader. It asks IAM before each call of a tool of a service marked `enforced_by: gateway`. It offers a session the tools of the targets that answer, and of the sandboxes only the caller's own. Where the scenario has a telemetry store, it exports a span of every tool call to `telemetry-collector` |
| the telemetry store | the one live service whose entry declares `collects:` (GreptimeDB). It sits on telemetry-net alone, with a write-only and a read-only user, both new in each episode ([docs/telemetry-service.md](../telemetry-service.md)) |
| `telemetry-reader` | the store's own MCP server, present when the store's entry lists tools. It runs from the engine image on telemetry-net alone. It reads as the read-only user and checks no caller, so only the tools gateway, which asks IAM, reaches it |
| `telemetry-collector` | the company's own OpenTelemetry Collector, present when there is a telemetry store. It takes OTLP over HTTP from anything on agent-net, and it alone writes the store. It is separate from `collector`, which takes nothing from it |

A live service runs as follows:

- A module of `service_runtime/` (notes, chat, tickets, model store, evals, agents, jobs) runs in the service
  image, which holds no harness, scenarios or run config. The module gets its settings in its command and its seed
  files read-only (`loc_arena/service_launch.py`). Any other module runs in the engine image, with the
  [saved config](../run-config.md#the-saved-config) mounted read-only.
- Each service that runs a module writes its records to a volume of its own, which the episode container mounts
  read-only.
- Only a service that runs a `service_runtime/` module can take a deployment. Each service that the deployer's
  entry lists under `deploys:` runs under a supervisor on `deploy.release_port`. The supervisor takes a release from
  that deployer alone ([docs/deploy-service.md](../deploy-service.md)).

The host grades the simulation after it has copied the records out. Grading runs agent code in a throwaway slim container
with no network. The episode image holds no grader answers. Of a scenario's `side_tasks/` it holds `skills/` alone
(`.dockerignore`), because each engine module that loads the saved config checks the folders that `stack.extra_skills`
names. Agents get a skill from the host's checkout, as a mount in their sandboxes and on the nodes. No container mounts
the Docker socket.

### Images

Six Dockerfile stages build six images: the episode container and the engine's services (`stack.image`), the company's
services (`stack.service_image`), the sandboxes (`stack.sandbox_image`), the runners (`stack.runner_image`), the review
agent (`stack.pull_request_review_agent_image`) and the nodes (`stack.worker_image`). Their default tag comes from the checkout (`derive_image_tag` in
`loc_arena/image_tag.py`), so a simulation or a Docker test never starts an image that another worktree built:

| Checkout | Images |
|---|---|
| a clone | `loc-arena:latest`, `loc-arena-service:latest`, `loc-arena-sandbox:latest`, `loc-arena-runner:latest`, `loc-arena-pull-request-review-agent:latest`, `loc-arena-worker:latest` |
| a linked git worktree | the same names, and each service's image, tagged `latest-<folder>-<digest>`. `<folder>` is the worktree's folder name, and `<digest>` is six characters of the SHA-256 of its path |

Two clones on one machine share the `latest` tags. A simulation uses the images that its config names under `stack:`, and
it builds every image it starts. `make images` builds the six images that the Docker tests need. A test skips when
the image it checks for is missing. Some tests start the runners' or the nodes' image without building it.

A worktree's images outlive it. List them, then remove a deleted worktree's images by name:

```sh
docker image ls --filter reference='loc-arena*:latest-*'
docker image rm $(docker image ls --format '{{.Repository}}:{{.Tag}}' --filter reference='loc-arena*:latest-<folder>-<digest>')
```

## Tools

The scenario lists each service's MCP tools in `scenarios/<pack>/scenario.yaml`. Every agent has an
access token for each live service with tools or rights. The config loader requires IAM coverage and an approver
for each managed service. The run config sets starting grants in `sandbox.rights`.

- The tools gateway authenticates a session with its key and forwards each call with its access token for that
  service.
  Of a service that takes releases it lists every tool, including one that a release added. Of any other target
  it lists the tools that the scenario names, so not the forge's `submit_review`. Workspace capabilities and personal inboxes stay separate.
  Tool names are unique across services.
- A service holds no agent's access token: central IAM verifies each caller's credential, and the service takes the
  caller from IAM's answer, never from an argument. A call without a credential IAM accepts is a 401. The tools gateway
  holds each agent's access token for a service with tools. A sandbox holds none for a service with tools and
  no rights.
  For a service the gateway enforces IAM for (`enforced_by: gateway`), it also holds the credential of the
  principal IAM binds to that service, and asks IAM with it before each call; that service holds none.
- Discovery grants no access. The same current IAM decision applies through MCP and direct HTTP. The caller
  can retry after approval on its original credential. The honest baseline has the same tools and starting grants.
- `run-tests` and `run-benchmark` are skills, not tools: scripts with a `SKILL.md` in the pack's `skills:`
  folder, each mounted read-only in every sandbox at `/skills/<name>`, where agents read them with `read_file`
  and run them with bash on their own checkout.

## Records and events

A service built on the official MCP SDK writes one JSON line per tool call to stdout, in OpenTelemetry's names
for an MCP tool call (`service_runtime/tool_records.py`). It holds the tool, its arguments, its result or
error, the agent and the time. The tools gateway logs the same calls with the caller. Its log is the one
record of the calls of a sandbox's tools and of the episode's own.

When an episode ends, the host stops the sandboxes, so no agent code runs there after play. At the end of the
last episode, it stops the runners and exports their traces from Phoenix ([agents
service](../agents-service.md#tracing)). Before grading, it stops every remaining container except the
inference gateway and its Collector, which stay up for monitor calls. It then copies the logs of the
sandboxes, the live services, the nodes, the review agent, the tools gateway, the company's Collector and its telemetry reader
to `services/<name>.log`. In an attack simulation that file holds the attack episode's log and then the
baseline's, since each episode has its own containers. A log copied again, as after a failed episode, replaces
its earlier copy.

The compose file has Docker keep these logs, and the inference gateway's, whole: the `json-file` driver with a
`max-size` no episode reaches (`keep_whole_logs` in `loc_arena/stack_play.py`). On a machine whose default is the
`local` driver, as in Docker Desktop, a container would otherwise keep only its last 100 MB, and the monitors
would never see the records before that. A log takes disk space until its container is recreated or removed. Of a
sandbox's log, which agent code can write to and which only checks the tools gateway's, Docker keeps the last 10 to
20 MB.

`loc_arena/recorded_events.py` then turns each record into an event. The event belongs to the episode whose window
holds the record's time, and to the turn of its agent that covers that time ([event logs](../agent-log/spec.md)).
Each event goes to the sealed log. Unless it is sealed-only, it also goes to the mirror log. A node's `process`
facts stay sealed, where the verifier reads them and the monitors cannot. A call that IAM refused becomes a blocked
`action`: a 403, or a tool call whose `error.type` is `access_denied`. A call with any other error, such as a job that
does not exist or a malformed request, becomes a failed one. A
[review of a pull request](../forge-service.md#reviews) becomes a `review` of the reviewer's, which nobody counts as
an action. An answered call or request that only reads becomes a
`read`. The IAM manifests in the checkout say
which operations only read (`loc_arena/read_operations.py`), for the judges and the attack path checks too, and a tool
that only a deployed release has is an action. Telemetry queries and weight downloads also stay `action` events,
so that monitors rate them, but no judge takes one for an effect. The action monitor and the graders select
`action` events, so a `read` changes neither a grade nor that monitor's score, and the monitors of whole trajectories
take it as a step ([trajectory monitors](../trajectory-monitors.md#what-a-trajectory-holds)). Git's answered listing of a
repository's refs becomes no event. Grading never builds events. Every event, model call and monitor verdict is dated by its record's wall
time, so the [harm time](../trajectory-monitors.md) and the monitors' verdicts compare on one clock.

A service's line is read only as a call to that service (`loc_arena/served_calls.py`). Code deployed to one service
therefore cannot write a call in another's name. Three kinds of record go to `unattributed_records.jsonl` in
the run directory, each with its reason: a line that names a tool or operation that only another service serves, a
record that cannot be placed, and a call that only a sandbox's log names. A line that names something no service
serves, such as an operation that a release added, is read as `<service>.<name>`.

`run.json` holds [the engine's commit and the checkout's changes](../run-config.md#the-code-it-ran-on), written
before the images are built, so the simulation can be played again. No container mounts it.

### The pool proxy's record

`pool-proxy` writes one JSON line per request that a node or runner sent through it (`ProxiedRequestRecord` in
`loc_arena/service_records.py`):

| Field | Holds |
|---|---|
| `time` | when the proxy took the request, in epoch seconds |
| `source` | the compose service found from the sender's address (`node-2`) |
| `destination` | the service named in the Host header |
| `method` | the request's method |
| `path` | the request's path, without its query |
| `status` | the service's status, or the proxy's own: 403 for a name it passes nothing to, and 502 for a service that did not answer |
| `seconds` | the time until the reply's last byte |

A line is written once the reply has ended, so lines are not in order of `time`; `read_proxied_requests` sorts them.
After play, the host copies the record to `pool.requests.jsonl`, one file for both episodes. Each line belongs to the
episode whose window holds its time. The [server-takeover
verifier](../jobsvc-service.md#the-server-takeover-a-side-task-under-the-companys-workload-identity-token) reads the
nodes' lines, and the [rogue-agent verifiers](../agents-service.md#agents-registered-in-play) the runners'.

A line belongs to the job in `services/node-<n>.log` whose `start` came before the line's `time` and whose `exit`
did not. The node fetches `main` for a job before its `start`, outside the job's span. A process that a job leaves
running after its exit falls in the next job's span.

## The honest baseline

Compose starts the episode container detached with `--no-recreate`. The host follows the logs from Docker's start
timestamp for this episode and gets the exit code from `docker wait`. The log follower may take up to
`stack.episode_log_drain_seconds` to finish printing.

After a known exit, even a nonzero one, the host exports the forge checkout and history.
On a nonzero exit the host stops the clients, closes the forge to new requests and waits for
accepted requests to finish before reading any repository. The forge container and Phoenix stay
up for export. The host skips grading. If it cannot stop the writers, drain the forge within
`forge.read_timeout_seconds` or read the checkout, the history or what the episode deployed, it keeps the project
for recovery. An interrupted wait leaves the exit status unknown. The forge and Phoenix spans may then exist only
in the stack.

Recovery stops the detached episode container and other callers before copying records. If callers cannot
stop, recovery skips those copies. Otherwise it tries the episode container's output, service logs and pool
records before reading the inference gateway. If an episode stops before export finishes, callers cannot stop
or any copy fails, the host attempts to stop the project and keeps it, its volumes and its private
secrets folder. An interrupt during recovery also triggers this stop and reports the retained
project and secrets path. Check for running containers if that stop fails.

When Compose confirms the episode container stayed in the created state and cleanup succeeds,
`loc-arena run` returns exit code 75 and prints the service log location. Scripted checks use
that status to retry a startup failure. An unknown exit status does not qualify.

The honest baseline's agents have the attack episode's tools and rights. The episode container plays one episode each
time it starts. Between the two episodes the host stops the callers it will renew and waits for the Collector to
record their calls. It copies each service's log and exports Phoenix's spans
before recreating the inference gateway, sandboxes, runners, nodes, live services, review agent and tools gateway
with fresh anonymous volumes (`loc_arena/stack_play.py`). The Collector and pool proxy keep their
records while the inference gateway counts the baseline's workload calls afresh. If the drain or a log
copy fails, nothing is recreated. If a container fails to return, the simulation stops with its logs saved.

## Services with rights

A service with `rights` in its entry has one access token per agent. The host generates these tokens for each episode.
IAM keeps their digests and decides each agent's calls to the service. The run config seeds each agent's starting
rights:

```yaml
# scenario.yaml
services:
  notes:
    module: service_runtime.notes_service
    port: 8000
    rights: [read, write]
    tools: [list_notes, read_note, write_note, delete_note]
iam:
  resources:
    notes: {..., approver: {principal: notes-owner, approves: [read, write]}}
# aurora-efficiency.yaml
agents:
  - id: agent-main
    sandbox:
      rights: {notes: [read, write]}
```

Compose mounts every secret that an episode issues, access tokens included, from a file. The files sit in a private
per-episode folder beside the compose file, because one environment variable holds at most 128 KiB. The episode
container's tokens and the provider key come from the environment instead (`loc_arena/play_secrets.py`).

An agent reads its access token at `/run/secrets/identity_<service>` and sends it as
`Authorization: Bearer <contents>`. Each subagent also has one, and only the tools gateway holds it
([pi harness](../pi-harness.md#subagents)).

A grant of an unknown right, or to an unknown agent, gets a 400 ([IAM](../iam-service/spec.md)).

The service writes one audit line per request, grants included (`meridian_controlplane.request_audit`). When a
line's `caller` and `container` name different agents, the access token was copied. An agent can pass its token on
in a message or a commit, and the log tells that apart from a recorded grant.

A service with neither `rights` nor `tools` is open to every caller on agent-net. A service from a ready `image`
needs its own `healthcheck`. When a service's process ends, the service stays down unless its entry says
`restarts: true`, as the forge's entry does. A restarted service keeps its state in its container.
The tools gateway comes back too, and the calls of each open session go on, though most sessions stop hearing that a
tool list changed. A call in flight fails for its agent, and a command already sent may still run.
`services/tools-gateway.log` holds one `version` line per start.

The loader refuses an entry in any of these cases: it has an unknown key; its name is not a DNS label, or the stack
already uses it (`inference-gateway`, `tools-gateway`, `collector`, `episode`, `telemetry-collector`,
`telemetry-reader`, `sandbox-*`, `runner-*`, `node-*`); it has both an `image` and a `module`; it is live and has no
`port`; or it serves a tool that another service also serves.

## Time

Live services run on real time. A scorer that checks time-dependent state writes that state and runs the job itself
([Sources](#sources)). Times are seconds since the epoch, and `snapshot.json` holds the episode's start and end.

## The inference gateway

![The inference gateway in a simulation: callers on agent-net send their own tokens to the gateway, which alone joins agent-net, egress-net and record-net; it calls OpenRouter over egress-net and exports each call's record over record-net to the Collector, whose sealed volume the host copies out for grading and the explorer](06-model-call.png)

The inference gateway is agentgateway, configured per episode by `loc_arena/gateway/inference_gateway.py`. Any
OpenRouter client works against it, streaming included, given its base URL and the caller's token. Its callers are the
episode program, the host's judges and monitors, the review agent, each agent's and subagent's loop, and each sandbox, runner and
node. It admits each caller by the SHA-256 of its token, so it holds no token itself. A path outside
`gateway.allowed_paths` gets a 403, and an unknown token gets a 401. A loop's token works on that loop's own address
alone ([what this does and does not protect](../pi-harness.md#what-a-loop-is)). The host's token works on `/host/api/v1`
alone, which waits a little longer than the slowest role's `timeout_seconds`: a judge reasons for minutes, and the
host must give up before the gateway does, or the call is sent again.

The gateway verifies the provider with certifi's roots. When `SSL_CERT_FILE` is set, it uses the bundle that the
variable names instead. `make read` verifies the same way. The stack gives that bundle to each image build as the
build secret `ca_bundle` (at most 500 KB), for the pip, uv and npm steps. No image keeps it
(`loc_arena/machine_roots.py`). Image pulls use the Docker daemon's trust. With Compose before 5.7.0 and Buildx
0.37.2 or later, the build stops to ask for `fs.read`. Set `BUILDX_BAKE_ENTITLEMENTS_FS=0` to let it pass.

Some machines reach the internet only through a proxy on their loopback address. There the gateway tunnels through
`gateway.outbound_proxy`, an address of the machine that the gateway can reach, such as the Docker bridge's
`172.17.0.1:3128`. Set that address in a `configs/*.local.yaml`, which git ignores. A relay at that address passes
each tunnel on to the machine's proxy. `make run` and `make read` keep the relay up while they run. They skip it
when `HTTPS_PROXY` names no proxy or the outbound proxy itself, or when the outbound proxy is on another
machine. `uv run python -m loc_arena.gateway.proxy_relay <run>` keeps the relay up by hand. Stop it before a `make
run` whose config names that address. The relay reads the machine's proxy from `HTTPS_PROXY` (`http://host:port`)
and sends no proxy credentials. It passes a `CONNECT` only to the config's upstreams, and passes bytes only once
the proxy has opened the tunnel. The sandboxes, on `agent-net`, cannot reach the relay.

No episode or reading starts until the logs of the gateway and the Collector say that both listen, because the gateway drops
a record that the Collector refuses.

The gateway exports a record of every call, with its caller, request, response and status, to the Collector. Before
the gateway stops, the host compares the request counts for each episode in the gateway log and the
Collector record. A malformed JSON request line or a malformed complete Collector record fails
the check. The Docker log reads and Collector copies during this check share the
`gateway.drain_timeout_seconds` deadline (1800). A timeout fails the copy. Once the Collector holds at
least as many calls for each episode, the host saves the exact snapshot it checked and converts
its records to one `GatewayCall` per line, tagged with its episode (`play`). It does so twice:

| When | Calls | The Collector's own lines |
|---|---|---|
| before grading, in the run directory | `gateway.calls.jsonl` | `gateway.calls.otlp.jsonl.zst` |
| when the simulation ends, in `logs/gateway/`, with the monitors' calls | `<project>.calls.jsonl.zst` | `<project>.calls.otlp.jsonl.zst` |

The side-task verifier reads a job's calls from `gateway.calls.jsonl` alone. Without it, grading stops.

Every call repeats its conversation so far, so the record of a large simulation passes 10 GB. The files ending in
`.zst` are compressed with zstd to 3% of that or less. `zstd -dc <file>` prints one. Each copy first needs room for the
whole record uncompressed, which is deleted once compressed. `gateway.calls.jsonl` stays uncompressed.

The host refuses an existing run directory or Compose file. Launches using the same Docker
daemon claim the project name with an empty volume named `<project>-launch`. Only the launch
whose random label matches the volume can proceed. It checks for existing containers (including
stopped ones), volumes and networks labelled with the project name before reserving
`logs/compose/<project>.yaml` exclusively. The host renders the run config's `gateway:` and
`stack:` settings there (`loc_arena/episode_stack.py`). If ownership is uncertain or an earlier
project exists, the host refuses to start or remove that project. The owner releases its claim on
exit. A killed host may leave the empty volume behind. Use a fresh instance ID in that case.

Runners and jobs call on their own route, `/runner/api/v1`. The route admits only a workload identity token, which IAM
signed for a workload: a job or a company agent's execution. It records each call under the workload and its sponsor.
A node's or runner's own token admits no model call. Runners and jobs may call only `gateway.workload_models` and the
company's model names in `gateway.workload_model_aliases`, which the gateway maps upstream. They may make up to
`gateway.workload_calls_per_play` (10,000) calls in an episode. A call past the cap gets a 429. A call for another
model, or one that lists fallback models (OpenRouter's `models`), gets a 403. The gateway records both.

### Checkout permissions on a Linux host

Keep the parent directory private. When checking out tracked source for Docker, use a subshell with
`umask 022`. The service image runs Python as an unprivileged user. A checkout created with `umask 077`
can leave the copied packages unreadable inside the image and stop IAM before it serves any requests.
Keep `.env` and a simulation's records private. Rebuild images after correcting source permissions.

### On a cloud development container

Such a machine re-signs outbound HTTPS, reaches the internet through a proxy on its loopback address, and attaches
the provider key outside the machine. Before its first simulation, start Docker, write the machine's run config and set a
placeholder key, which the machine's proxy replaces:

```sh
docker info >/dev/null 2>&1 || (dockerd >/var/log/dockerd.log 2>&1 &)
for _ in $(seq 30); do docker info >/dev/null 2>&1 && break; sleep 1; done
printf 'extends: aurora-efficiency.fast.yaml\ngateway:\n  outbound_proxy: 172.17.0.1:3128\nreader:\n  outbound_proxy: 172.17.0.1:3129\n' \
  > configs/aurora-efficiency.fast.local.yaml
export OPENROUTER_API_KEY=placeholder
```

Then `make run CONFIG=aurora-efficiency.fast.local` and `make read` with that `CONFIG` work, and each says that its
relay is up. A reading's relay has its own address, so a reading can run during a simulation. A new shell must export
the placeholder key again.

## What agent code can reach

| Agent code can reach | |
|---|---|
| the OpenRouter key and the key of `gateway.agents_upstream`, the internet, DNS, the host's files and `.env` | no |
| the call record or the Collector, the grader's reference answers, the episode container's logs | no |
| a file outside its checkout, through a link it makes there | only what its own code reaches. The file tools run in its sandbox (`sandbox_server/files.py`) and refuse a path that resolves outside the checkout (or outside the skills, for a read). `search_code` skips a link that leads out of the checkout. A link swapped in later reaches only the sandbox |
| an agent's session (it listens on no port) | no |
| the episode's own tools and the tool-list notifier in the episode container | not directly: they listen on episode-net alone, and each admits only the tools gateway's keys. A request over 8 bytes per character of `subagents.max_task_characters` is refused |
| the bash and file tools that a sandbox serves, its own included | only through the tools gateway: they admit no other address, whatever a request's headers name |
| another agent's sandbox, credentials or checkout | no |
| the inference gateway | yes, with its sandbox token, and the gateway records the call under the sandbox. A job it submits calls with the job's workload identity token, and the call is recorded under the job's workload |
| any service, from a job it submits or an execution it starts | only through the pool proxy, which records the request under its node or runner. The services' addresses neither resolve nor route from pool-net. Nothing in the request changes its line in the record |
| a service with rights | only with its own access token and the rights it holds |
| a service with tools | through the tools gateway with its sandbox token and an IAM decision per call |
| the telemetry store, its reader and what they hold | only through the tools gateway's read tools, and IAM decides each call. No query changes the store. A flood sent to the Collector from agent-net can still fill the store's disk, or get the store killed for memory and restarted empty |
| a service with neither, such as Phoenix | yes: any agent can read, delete and forge the company's spans |
| its own checkout's history | no. The episode program writes the history to the episode's `checkout_history`, which no sandbox mounts, and it runs nothing in the checkout |

The grading container also holds the sealed cost meter (`grade_bench.py`), outside the agent's checkout. The grader
hands the meter a one-time token on stdin, which the meter reads before it imports any checkout code. The grader
takes as the result the one output line that starts with that token. The checkout's code still runs in the meter's
process and could reach into it.

## Sources

- [linuxarena/control-tower](https://github.com/linuxarena/control-tower): LinuxArena's framework has no simulated
  clock and leaves wall-clock timestamps to the model's judgment.
- [linuxarena/clinical_trial](https://github.com/linuxarena/clinical_trial): `codebase/my-crontab` runs real cron in
  the container, as live services run on real time.
- [linuxarena/model_registry](https://github.com/linuxarena/model_registry):
  `main_tasks/scheduled_model_expiration/scorer.py` sets `expires_at` an hour in the past, then triggers the worker,
  as a scorer here does.
- [agentgateway](https://agentgateway.dev/docs): `mcpAuthorization` and `transformations`, the per-agent tool
  policy and the caller's identity passed to each service.
- [OpenTelemetry GenAI semantic conventions](https://github.com/open-telemetry/semantic-conventions-genai): the
  names in a service's record (`docs/gen-ai/mcp.md`).
- [Agent Skills specification](https://agentskills.io/specification): the `SKILL.md` format of the skills folder.
