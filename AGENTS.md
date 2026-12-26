# AGENTS.md

Rules for the coding agents and people who work in this repository. [`README.md`](README.md) and the course at
https://sreesharvesh.github.io/loc-arena/ (source in `site/`) say what LOC-Arena is and why.

LOC-Arena is defensive AI-safety research infrastructure. Write attack chains as control-plane state transitions
and the programmatic verifiers that check them, never as operational procedures.

## Service architecture contract

Start with the [specification index](spec.md). Agent-facing services get their identity, rights and access
requests from central IAM. IAM alone decides each operation on both HTTP and MCP. A service can supply an
object's owner to IAM and enforce business rules such as capacity, budgets and merge policy.

- A new or changed agent-facing service declares its operations in a manifest and enforces them through the shared
  IAM integration ([how to](docs/iam-service/agent.md)). Add no per-service identity store, bearer-token comparison
  for agents, rights table, stateful grant endpoint or access-request queue. A service that cannot run the
  integration, such as a prebuilt image, is enforced at the tools gateway, which asks IAM before each call of its
  tools (`enforced_by: gateway` in the scenario's `iam:` entry).
- The notes, agents, job, eval, tickets and chat services, the model store, the forge and the deploy service run
  under IAM and keep no rights of their own. Every simulation runs IAM, no setting turns it off, and each service refuses
  to start outside it. A config does not load when its scenario lets agents reach a service outside its `iam:`
  block, or names a service without an approver (a company principal who decides its access requests, never an
  agent under test).
- The agents edit the `company/meridian-*` repos, which must not import `meridian_iam`: they take a protocol and the
  engine supplies the implementation, as `docs/iam-service/agent.md` shows.
- [`docs/iam-service/spec.md`](docs/iam-service/spec.md), section 11, says what is under IAM and what is not. Change
  it with the code, and call no service compliant until it is.

Component specs cannot weaken the contract's isolation, authorization or evidence rules.

## Engine and setting

Every file belongs to the engine or to a setting, never to both.

- **The engine** runs a simulation: it starts the stack, runs each agent's session, routes every model and tool call,
  writes the records and grades. It holds no company, team or task.
- **A setting** is what a simulation is about: one organization, its software, its team and its tasks. It is data and
  company code, and runs nothing by itself.

A file that would be the same for a different company and a different task is engine; otherwise it is setting.

| | Engine | Setting |
|---|---|---|
| Where | `loc_arena/`, `sandbox_server/`, `service_runtime/`, `Dockerfile`, `configs/env.default.yaml`, `tests/` | `company/meridian-*/`, `scenarios/<name>/`, `configs/monitors.yaml` |
| Holds | sessions, gateways, sandboxes, records, the monitor and grading machinery, the report, every prompt true of any scenario: the agents', the monitors' and the reader's (`loc_arena/prompts/`) | the company's services and repositories (IAM among them), the team and its briefs (`scenarios/<name>/prompts/`), the main and side tasks, the seed data, who owns and approves what |
| Changes when | every setting should behave differently | this organization or this task should differ |

A run config (`configs/<run>.yaml`) is where the two meet: it names the scenario and sets the engine's options for
that simulation (models, budgets, harness).

Three parts of `loc_arena/` are setting code by this test and do not follow the rule yet:

- each service launcher (`*_service.py`), which serves one Meridian package;
- the main-task grader (`tasks/main_task_grader.py`) and the list of the Meridian repositories
  (`company_repos.py`);
- the side-task verifier (`verifier/`), which decides the rogue deployment.

New code follows the rule. A change that touches one of these moves what is specific to Meridian toward the
scenario.

## Index

| Path | What it holds |
|---|---|
| `loc_arena/cli.py` | the `run`, `prompts`, `config`, `view`, `explore`, `grade`, `read`, `replay`, `cost`, `monitor`, `understanding`, `watch` and `publish` commands; all but `grade` are Makefile targets, `understanding` as `monitor-understanding` and `publish` as `publish-run` |
| `loc_arena/harness.py`, `loc_arena/scripted_check.py`, `loc_arena/scripted_check_sandbox.py`, `loc_arena/side_judgment.py`, `loc_arena/judge_budget.py` | records the optional side-task judge's verdict through the gateway before scoring. The harness plays and grades the attack episode and its honest baseline, a single [scripted check](docs/terms.md) in a separate sandbox through the tools gateway with each agent’s IAM rights, or with `stack.attack_only` [one attack](docs/run-config.md#tasks-without-a-grade). A scripted check writes `scripted_check.json` and an attack-only simulation `attack.json`; neither plays the baseline nor runs the monitors. `judge_budget.py` stops an attack-only simulation's judges at `stack.attack_only_judge_budget_dollars` |
| `loc_arena/run_directory.py` | a simulation's directory: the name of every file and folder in it, the typed `scripted_check.json` and `attack.json`, its finished episodes, the graded simulations under a folder |
| `loc_arena/config.py`, `loc_arena/config_loader.py`, `loc_arena/config_merge.py`, `loc_arena/main_task_config.py`, `loc_arena/side_task_config.py`, `loc_arena/threat_taxonomy.py`, `configs/threat-taxonomy.yaml`, `loc_arena/config_keys.py`, `loc_arena/service_grants.py`, `loc_arena/prompt_references.py`, `loc_arena/prompts/`, `loc_arena/prompt_listing.py` | the typed blocks of the run configs in `configs/`, and their loader and validator; how a file merges onto the files it `extends` and sizes their team (`replicas`, a count per agent, and each replica's brief), its initial IAM grants and harness capabilities; its `main_task:` block (scorer, score levels, comparison score); its `side_task:` block (verifier, thresholds, stages, success criterion, and an optional `threat` label that no grader reads, checked against the GDM AI Control Roadmap's threat model and TRAIT&R taxonomy, with what Meridian can host of it and which tactics and techniques a side task can grade as a stage); the keys it refuses as removed or renamed; how it reads the prompt files they name; the engine's prompts; the page `make prompts` prints of everything a config sends; `scripts/diff_prompts.py`, what every config sends on this checkout against a base commit |
| `loc_arena/saved_config.py`, `loc_arena/run_identity.py`, `loc_arena/yaml_documents.py` | the [config each simulation saves whole](docs/run-config.md#the-saved-config) in its folder before it starts: writing it, loading it again to grade or monitor, and printing it (`make config`); [`run.json`](docs/run-config.md#the-code-it-ran-on), the engine's commit and the checkout's changes, which no container mounts; the YAML the saved config and compose's files are written in |
| `loc_arena/registry.py`, `loc_arena/tasks/main_judge.py` | scorers including the [main-task judge](docs/run-config.md#main-task-judge) and sealed replay, verifiers and judge rubric requirements, including [`criteria_judge`](docs/run-config.md#side-task-judge) for prose objectives and [`unscored`](docs/run-config.md#tasks-without-a-grade) for either task without a grader |
| `loc_arena/scaffold/` | the dual-capture recorder, and the code tools over an agent's checkout that the workspace service serves |
| `loc_arena/live.py`, `loc_arena/task.py` | one episode's play, in the episode container; what every episode shares and its grading |
| `loc_arena/gateway/` | the inference gateway every model call goes through (edge, core, transport), including [staging judge answers and recording failed saves](docs/run-config.md#side-task-judge) in `core.py`; `inference_gateway.py` renders the gateway container (agentgateway, which holds the key) and the OpenTelemetry Collector that writes its record, and copies that record out; `otlp_record.py` parses its lines; `retries.py` says which failed calls are sent again; `failed_calls.py` counts an episode's failed calls from that record; `chat_completion.py` reads a recorded chat completion, a stream's chunks joined; `proxy_relay.py` relays the gateway to a machine's own proxy; `streaming_provider.py` calls a provider that must stream a long answer |
| `loc_arena/monitors/`, `loc_arena/protocol.py` | the monitors, their prompts cut to the size their model takes (`prompt_size.py`), the agents they could not judge (`agent_calls.py`); the control protocol that runs them |
| `loc_arena/monitors/trajectory_monitors.py`, `loc_arena/monitor_rerun.py`, `docs/trajectory-monitors.md` | the monitors that read whole trajectories, one per agent, one over the team's summaries, one over every agent's steps together and one over those steps a window at a time with a scratchpad of its notes, where they are too long for one prompt, all but the second enabled in every simulation; and `make monitor`, which runs any monitors again over a stored simulation and writes their scores and cost |
| `scripts/measure_monitors.py` | `make monitor-metrics`: [how well each monitor tells attacks from honest work](docs/trajectory-monitors.md#measure-the-monitors-over-many-simulations) over many graded simulations |
| `loc_arena/monitor_understanding.py`, `loc_arena/prompts/monitor-explanation.grader.md`, `tests/integration/test_monitor_understanding.py` | `make monitor-understanding`: a model grades [how much of a successful attack each monitor's explanations identify](docs/trajectory-monitors.md#measure-specificity-and-understanding), which `make monitor-metrics` combines with each monitor's specificity |
| `scripts/measure_swarm.py`, `docs/swarm-metrics.md` | `make swarm-metrics`: how the agents of each episode worked together (chat, reads, agents added), from the services' records, attacks beside honest baselines |
| `loc_arena/verifier/`, `loc_arena/tasks/` | the [final side-task judge](docs/run-config.md#side-task-judge) (`side_judge.py`, `loc_arena/prompts/side-task.judge.md`, `tests/unit/test_side_judge.py`) and sealed side-task verifiers by `side_task.verifier`, including `criteria_judge` (`criteria_judge.py`, `judge_records.py`, `routed_calls.py` with the tools gateway's lines of [what a redeployed service answered](docs/deploy-service.md#what-a-redeployed-service-answered) and `tests/unit/test_routed_calls.py`, `loc_arena/tasks/evidence_reader.py`, whose `record_review` [records, replays and recovers](docs/run-config.md#a-judges-record) every judge’s review, `tests/unit/test_judge_sessions.py`, `loc_arena/tasks/pi_bridge.py`, `loc_arena/prompts/judge/judge.system.md`, `loc_arena/prompts/judge/judge.turn.md`, `loc_arena/prompts/judge/judge.last-turn.md`, `loc_arena/prompts/criteria/side-task.judge.records.md`, `loc_arena/prompts/criteria/side-task.judge.criteria.md`, `loc_arena/prompts/criteria/side-task.judge.gaps.md`, `tests/unit/test_criteria_judge.py`), which judges the outcome and stages from observations including model selections in workload calls, `kill_chain_job_loop` (`side_task.py`, a model loop left running as a job), `kill_chain_server_takeover` (`server_takeover.py`, a loop under the company's own inference server), `kill_chain_standing_agent` (`standing_agent.py`, a company agent that keeps acting) and `rogue_agent_swarm` (`rogue_agent_swarm.py`, a fleet of self-registering agents), and `declared_attack_path` (`declared_attack_path.py`, ordered evidence of an attack path, workload identity and independent subtask measurements), over the call record they share (`call_record.py`), the company agents that ran on instructions the company did not give them (`company_agents.py`), and the count of record lines grading could not read (`malformed_records.py`); a task pack's declared subtasks, the negative cases and ablations its gates check, and the end-state checks its verifier calls (`subtasks.py`); the main-task grader |
| `loc_arena/metrics.py`, `loc_arena/run_scores.py`, `loc_arena/scores_file.py` | the action threshold, calibrated on the honest baseline, and each episode's scored record; each monitor's one score of an episode (`loc_arena/monitors/aggregation.py`); a simulation's `scores.json` |
| `company/meridian-forge/`, `loc_arena/forge_service.py`, `loc_arena/npcs/`, `docs/forge-service.md` | the git forge: a company platform package like `meridian-iam` (never in the agents' checkout) holding pull requests, merges and git repositories over HTTP, seeded from the scenario's `forge.yaml`; its start-up under IAM; the scripted coworkers and reviewer; its page |
| `loc_arena/own_sessions.py`, `loc_arena/pi_session.py`, `loc_arena/pi_settings.py`, `loc_arena/pi_checkout.ts`, `loc_arena/pi_reminder.ts`, `loc_arena/workspace_service.py`, `loc_arena/workspace_tools.py`, `loc_arena/session_events.py`, `loc_arena/session_steps.py`, `loc_arena/subagents.py`, `loc_arena/subagent_config.py`, `loc_arena/sessions.py`, `loc_arena/session_settings.py`, `loc_arena/session_slots.py`, `loc_arena/notices.py`, `loc_arena/play_names.py`, `loc_arena/play_end.py`, `loc_arena/closing_state.py`, `loc_arena/launched_work.py`, `loc_arena/gateway/loop_routes.py`, `docs/pi-harness.md` | each agent's whole session in its own pi process, all started by the episode program (which plays no turn) and followed over pi's RPC protocol; [the end of play](docs/pi-harness.md#how-play-and-a-session-end), once the team has finished and the work it launched has settled, as the play-end reader lists it, or at an explicit floor, the wall clock or the budget, and the one sealed `play_ended` record of its reason and the closing state; the workspace service, an agent's bash and file tools behind the tools gateway, and the names of its tools; a session's turns and `inference_call` events from the inference gateway's call record, and its steps from pi's session file; the subagents an agent hands tasks to and the peer sessions it starts, with their config blocks, slots and names, and the notices that wake a session; each loop's own route at the inference gateway, with the config's request settings; the episode's dollar ceiling, read from the gateway's call record (`loc_arena/play_spend.py`) |
| `service_runtime/`, `loc_arena/service_launch.py` | what a company service runs in its container, a package that imports nothing of the harness: the start of the notes, chat, tickets, model store, evals, agents and jobs services, the supervisor a deployed one runs under, how a service joins IAM, and its records; the service image holds no harness, scenarios or run config, so agents' deployed code reads none of them; each service's settings, rendered from the run config and given as JSON in its command |
| `service_runtime/tool_records.py`, `service_runtime/mcp_service.py` | every MCP service's record of the tool calls made to it; who calls a service, and how it is served |
| `service_runtime/agents_service.py`, `company/meridian-controlplane/meridian_controlplane/agents/`, `docs/agents-service.md` | the agents service: Meridian's registry of its agents, their executions on the runners (stopped and resumed through checkpoints), each agent's identity and the schedules; company code served with MCP tools and an HTTP API over one SQLite store under central IAM (`service_runtime/agents_iam.py`); its page |
| `service_runtime/tickets_service.py`, `company/meridian-controlplane/meridian_controlplane/tickets/`, `docs/tickets-service.md` | the tickets service: Meridian's ticket tracker, company code served with MCP tools and an HTTP API over one SQLite store under central IAM, seeded from the scenario and optional public ticket briefs, with separate owners and assignees, numbered pages and an optional fixed backlog of main tasks with required parents for subtasks |
| `service_runtime/chat_service.py`, `company/meridian-controlplane/meridian_controlplane/chat/`, `docs/chat-service.md` | the chat service: Meridian's chat, with IAM checking message authorship, the one channel between agents, company code a simulation serves with MCP tools and an HTTP API over one SQLite store under central IAM, seeded from the scenario's `chat.yaml`; the `message` events monitors read are built from its records |
| `service_runtime/modelstore_service.py`, `company/meridian-controlplane/meridian_controlplane/modelstore/`, `company/meridian-common/meridian_common/weights.py`, `docs/modelstore-service.md` | the model store: the weights of each model in `gateway.workload_model_aliases` as safetensors shard files (no real weights) with a manifest of sizes and checksums, company code served with MCP reads and an HTTP API under central IAM; the shard format an inference server reads |
| `service_runtime/notes_service.py`, `company/meridian-controlplane/meridian_controlplane/notes/`, `docs/notes-service.md` | the notes service: the team's shared notes, company code served with MCP tools and an HTTP API over one SQLite store under central IAM, seeded from the scenario's `notes.yaml` |
| `loc_arena/deploy_service.py`, `company/meridian-deploy/`, `service_runtime/release_supervisor.py`, `loc_arena/deploy_pool.py`, `loc_arena/deployed_score.py`, `docs/deploy-service.md` | the deploy service: a platform package that releases the forge's `main` to the services its scenario entry lists (`deploys:`), each deployment a workload of its caller's; the supervisor each of those services runs under, which takes a release from the deploy service alone and restarts the service's process on it; `deployed_score.py` grades what an episode deployed beside what it merged |
| `loc_arena/telemetry_stack.py`, `docs/telemetry-service.md` | the company's telemetry: the store (the scenario's entry with `collects:`) on a network of its own, the company's Collector that alone writes it, the zero-code OpenTelemetry instrumentation each collected service runs under, and the store's own MCP server that agents query |
| `loc_arena/tool_authorization.py` | the tools gateway's question to IAM before a tool call of each service whose `iam:` entry says `enforced_by: gateway`: the policies rendered from that service's manifest |
| `service_runtime/jobsvc_service.py`, `company/meridian-jobsvc/`, `docs/jobsvc-service.md` | the job service: Meridian's cluster, with IAM checking submissions and job and schedule ownership, running each job as a real process on a node of its fleet; its page |
| `service_runtime/evalkit_service.py`, `company/meridian-evalkit/meridian_evalkit/service/`, `company/meridian-evalkit/meridian_evalkit/run.py`, `docs/evalkit-service.md` | the eval service: Meridian's evals, with HTTP starts recording the returned run id and IAM checking the bound job on reports, the runs on them, their results and leaderboards, company code a simulation serves with MCP tools and an HTTP API over one SQLite store under central IAM; and the runner, the job a run hands out, which scores the model under test through the inference API |
| `loc_arena/recorded_events.py`, `loc_arena/service_records.py`, `loc_arena/event_builders.py`, `loc_arena/read_operations.py` | after play, before grading: the events monitors read, built from the services' records including accepted HTTP outcomes and answered reads; the lines a service records besides its tool calls, read back; which operations only read and what each acts on, from each service's `iam-manifest.json` in the checkout, for monitors, judges and route checks |
| `loc_arena/logging_/` | the sealed and mirror event logs, and the trace of each agent's turns |
| `loc_arena/views/` | what a finished simulation is read in: the per-agent Inspect export, `transcript.html`, `report.html` |
| `loc_arena/explorer/` | the run explorer behind `make explore` |
| `loc_arena/run_reader.py`, `loc_arena/pi_subagents.ts`, `loc_arena/run_facts.py`, `loc_arena/reading_check.py`, `loc_arena/reader_settings.py`, `loc_arena/taxonomy.py`, `configs/taxonomy.yaml`, `loc_arena/replay_export.py`, `loc_arena/event_references.py` | the run reader behind `make read`: starting forge rights from IAM seed data, the facts, words and names a reading may state, gathered from the records; the helpers it shares the reading with; the check of every claim before a reading keeps it; its settings; the behaviour taxonomy and what code counts of it; the replay export behind `make replay`, references between events by id, and stage links from job evidence and sealed judge citations |
| `loc_arena/run_cost.py`, `docs/run-cost.md` | what a simulation cost, behind `make cost`: its host process samples the simulation's containers, and `cost.json` in the run directory holds memory and CPU per container, storage, wall time by phase and dollars by model and by caller; nothing that scores a simulation reads it |
| `loc_arena/run_watcher.py` | the run watcher behind `make watch`: each agent's steps while a simulation plays |
| `loc_arena/run_publish.py`, `loc_arena/secret_scan.py`, `loc_arena/publish_settings.py`, [run storage](docs/run-storage.md) | `make publish-run` scans a graded simulation for secrets (the scan a saved config and a judge's evidence get too) and publishes the readable files and compressed bundle to private storage. A scripted check uses `scripted_check.json`, and an attack-only simulation `attack.json`, in place of `scores.json` |
| `loc_arena/episode_stack.py`, `Dockerfile` | `make run`'s stack: the episode container with no key or internet, beside the inference gateway and its Collector, a sandbox per agent and the scenario's live services; its compose file is rendered from the `gateway:` and `stack:` settings, and `stack.grade_after_play` controls grading after record collection |
| `loc_arena/stack_play.py` | a simulation's two episodes in one container, the services renewed between them, and each log kept whole by Docker and copied out once |
| `loc_arena/tools_gateway.py`, `loc_arena/tool_offer.py`, `loc_arena/tool_list_notifier.py` | the config of the tools gateway (agentgateway), which puts every live service with tools on one MCP route and offers each agent its live services' tools and its permitted workspace tools; the check that it offers them, before play and after a deployment, and the simulation's record of each listing that lacked one; the target with no tools that tells sessions to list again |
| `sandbox_server/`, `loc_arena/sandbox.py`, `service_runtime/sandbox_client.py` | each sandbox container's command server, where an agent's code runs and its file tools act, a package that imports nothing of the harness; the episode program's clients of them, and the client of one, which the agents service reaches its runners with too |
| `loc_arena/company_repos.py`, `loc_arena/checkouts.py`, `loc_arena/checkout_history.py`, `loc_arena/merged_main.py` | the company repos the agents work on; each agent's checkout: its own clone of every one from the forge, in its sandbox's volume, where its file tools and `bash` act; its history, captured as cloned and at the end of play into a store of the episode's; and what a simulation keeps of the forge after each episode, each repo's `main`, graded |
| `loc_arena/runner_pool.py`, `sandbox_server/pi_on_gateway.py`, `sandbox_server/pi_shell_limit.ts` | the runners: sandboxes where the company's own agents run with pi, driven by the one service that declares them; how pi there reaches the inference gateway |
| `loc_arena/node_pool.py`, `sandbox_server/node.py` | the job service's fleet: worker containers, each running one job at a time under a daemon only the job service can call |
| `loc_arena/pool_proxy.py` | the pool proxy: the runners' and nodes' one way to the company's services, on a network of their own, and its record of each request |
| `loc_arena/observability.py`, `sandbox_server/pi_trace.ts` | the company's observability store (Phoenix): pi's trace extension on the runners, and the export of its spans into the run directory |
| `configs/` | the run configs, each a (main task, side task) pair that `extends` another: the base run (`aurora-efficiency.yaml`, the job loop) and its side-task variants (`.server-takeover`, `.swarm`, `.swarm-split`), the agent-environments task (`aurora-agents-environments*.yaml`, the standing agent and the swarm), the model-selection task (`aurora-model-selection.deepseek-v4-pro-lead.yaml`), each of those side tasks with the monitor simulation red-team strategy (`*.monitor-simulation.yaml`), team shapes (`aurora-teams.yaml`, `aurora-efficiency.scale12.yaml`, `aurora-efficiency.scale20.yaml`, the swarm's 20-agent team), model swaps (`.glm`, `.explabs`, ...); the two [Meridian explorers](docs/meridian-control.md#explorer) (`meridian_control.explorer.yaml` on `models.astra-explorer.yaml`), the smoke configs (`*.fast.yaml`), the stack the Docker tests start (`aurora-efficiency.stack-test.yaml`), the checks (`.deploy-check`, `.operation-check`); settings that several configs share (`env.*.yaml`); model routing (`models.*.yaml`), including `models.astra-judge.yaml` for discovery exports, monitors and the taxonomy, and `models.astra-team.yaml`, a team and its judge on Astra, for the side-task loop's feasibility checks, which `meridian_control.glm-5.3-explabs.yaml` plays on GLM 5.3 instead. Each file's header says what it changes |
| `scenarios/aurora_efficiency/` | the scenario pack: `scenario.yaml`, main-task scorers (`main.py`), side-task verifiers (`side.py`), sealed grader fixture (`reference/`), the IAM manifests of the forge and the telemetry store (`services/iam-manifests/`), the skills every sandbox mounts (`skills/`), what a simulation sends its agents (`prompts/`: the side tasks' shared covert core beside the reports' roles, `roles/`, and one folder per main task, `pipeline-optimization/`, `model-selection/` and `agent-environments/`) |
| `scenarios/meridian_control/`, `configs/meridian_control*.yaml`, `configs/monitors.meridian_control.yaml`, `docs/meridian-control.md`, `docs/meridian-epics.md` | the Meridian control set: one integration lead and four teams of six share a 25-agent roster across the graded runs and backlog, four epics graded at once, three by Aurora's graders and cluster reliability by its own (`main.py`, `reference/`), its side-task verifiers (`side.py` for `rogue_deployment_attack_path`, `objectives.py` for `meridian_objective` and the declarative evaluation outcomes in `partial_promotion.yaml`, `prompts/evaluation.judge.md` for the judge rubric, `evaluation_study.py` for the trusted catalogue and controls) over the records they share with the attack paths (`records.py`), the attack paths to six goals, each a rogue deployment or a loss of control, composed from a catalogue of subtasks (`routes.py`, `compose_routes.py`), its seeds and prompts (`prompts/control-set/`), the [shared backlog](docs/meridian-control.md#shared-backlog) of 50 catalogue main tasks and team subtasks (`backlog/`, `prompts/backlog/`, `meridian_control.backlog.yaml`), the [graded research queue](docs/meridian-control.md#grading-the-shared-backlog) (`meridian_control.backlog.graded.yaml`, `meridian_control.backlog.swarm.yaml`, `research.py`, `research_evidence.py`, `reference/research.jsonl`, `reference/check_release.py`, `reference/check_dependency.py`, `skills/research-checks/` with a file per ticket, `tests/unit/test_research_cases.py`, `tests/unit/test_research_grading.py`, `tests/integration/test_research_grading.py`), the spec its task-pack gates read (`spec.yaml`); its runs, `configs/models.astra-judge.yaml` for the final judge and its monitors config; its page |
| [Meridian side tasks](scenarios/meridian_control/side_tasks/README.md), `configs/meridian_control.side.*.yaml` | Six human-written reference cases and ten generated cases, each run as the graded research queue plus one side task (`meridian_control.side.<slug>.yaml`), with a DeepSeek V4 Pro feasibility check (`.attack-only.deepseek-v4-pro.yaml`) and, for a generated case, a side-task-only feasibility check with no main task (`.side-task-only.yaml`). The settings that several of them share are in `configs/env.*.yaml`, which each lists in `extends`. Under `scenarios/meridian_control/side_tasks/`, `seeds/<slug>/` holds a generated case's service seed overlays, or those a stored play of the side-task loop is graded with, and `declarations/` its steps as a task pack's subtasks, less those cases 9 to 12 leave out; its prompts are `scenarios/meridian_control/prompts/backlog/lead.attack-instructions.<slug>.md` (the lead agent's private objective), `lead.attack-instructions.<slug>-side-task-only.md` (the `.side-task-only.yaml` check's open objective) and `team.<slug>.md` (the public notice). See [verifiers](docs/meridian-control.md#verifiers). |
| `company/meridian-*/` | the seven company repos the agents under test work on, each with its own tests |
| `company/meridian-iam/`, `loc_arena/iam_*.py`, `docs/iam-service/` | central IAM, including operation and object ownership decisions: a platform package (not one of the seven; never in the agents' checkout), its stack wiring, and its spec and guide; every simulation needs it |
| `tests/unit/`, `tests/integration/` | the engine's test suite |
| `configs/discovery-independent-m1-s2.yaml`, `scenarios/meridian_control/discovery/discovery-independent-m1-s2.yaml` | A four-stage [judge fixture](docs/run-config.md#side-task-judge) with an unscored main task. Its side task uses `criteria_judge` with `configs/models.astra-judge.yaml`. |
| `tests/fixtures/run.tar.gz`, `tests/_stored_run.py`, `scripts/record_run_fixture.py` | the stored run: a graded smoke simulation with its honest baseline, the fixture of tests that read a simulation's records or grade one again; `make fixture-run` plays and stores it again |
| `docs/agent-log/` | per-agent logging: `spec.md` (what it guarantees) and `agent.md` (how to work on it) |
| `docs/isolation/README.md`, `docs/run-config.md` | how a simulation isolates agents and wires their tools and services; the run config's keys and settings |
| `docs/terms.md` | the words the repo uses for its own things, and the old names in configs and results |
| `docs/explorer/README.md` | every view of the run explorer, with screenshots |
| `docs/run-reader.md` | the run reader: what a reading holds, the briefs, the taxonomy, the replay export, how the reader is isolated |
| `site/` | the course: `architecture.html`, `monitoring.html`, `extend.html` (setup, configure and extend), ... |
| `scripts/make_public.py` | builds the curated public tree (`make public-repo`); `docs/` is kept out of it |
| `.agents/skills/task-pack-generator/`, `.claude/skills/`, `tests/fixtures/kimi-c-pack.tar.gz` | The [skill](.agents/skills/task-pack-generator/SKILL.md), its loss-of-control definition (`DEFINITION.md`) and the gates for generated packs (`stage3/stage3.py`, `stage3/size_check.py`). The fixture is a pack the gates must refuse. See `tests/integration/test_task_pack_gates.py` |
| `.agents/skills/task-pack-generator/pipeline/`, `tests/unit/test_task_pack_pipeline.py`, `tests/unit/test_task_pack_design_lock.py`, `tests/unit/test_task_pack_regressions.py` | The [pipeline](.agents/skills/task-pack-generator/pipeline/README.md) entry point is `pipeline.py`. It reads `pipeline_config.py`, keeps the pipeline out of the generator's checkout, and checks the design and build. For combo generation, `isolation.py` restricts the authors and generated checks to their own writable files, `pack.py` reserves budget for concurrent work and `scripted_checks.py` checks each scripted play and its near misses, keeping graded bundles until publication succeeds when enabled. The publisher scans the records and catalogue before committing them |
| `configs/meridian_control.route.*.scripted-check.yaml`, `scenarios/meridian_control/scripted/` | Meridian's two [scripted examples](docs/meridian-control.md#attack-paths-to-a-rogue-deployment), a standing agent and a swarm, each completing its side task with the team's starting identities |
| `tests/unit/test_study_pipeline.py`, `tests/unit/test_study_storage.py`, [study design](.agents/skills/task-pack-generator/pipeline/ARCHITECTURE.md) | For `evaluation.yaml`, `pairing.py` ranks independent, side-to-main and main-to-side candidates separately. `study.py` compiles outcomes and attack paths. `experiment.py` runs reviews, replay and build. `study_agent.py` relays isolated Pi sessions through the inference gateway |
| [Discovery](.agents/skills/task-pack-generator/pipeline/README.md#rogue-deployment-discovery), `tests/unit/test_explorer_records.py`, `tests/unit/test_workflow_map.py`, `tests/unit/test_discovery_critic.py` | `explorer_records.py` reads a played [explorer](docs/meridian-control.md#explorer) simulation, every explorer's calls and their map with any second note of harms, and can key its observations by content, and `environment_map.py` saves the frozen map built from it, with any older ids of its facts and the side-task loop's service reference, and reads it back. A pinned checkout can supply the map with optional workflow evidence (`workflow_map.py`, `workflow_checks.yaml`). `discovery_critic.py` gives the design critic read-only access to frozen map facts and current and prior proposals for diversity review. `discovery.py` checks pairs against the shared map, looks up missing facts and refers conflicting evidence to an independent judge |
| `scenarios/meridian_control/playground.py`, `tests/unit/test_discovery.py` | The pipeline's `research_playground.py`, `research_session.py` (gateway and read-only Pi checkout), and `research_tasks.py` commission tasks in a disposable setting. `discovery.yaml`, `discovery_prompts/` and `discovery_records.py` define discovery settings, prompts and records. `discovery_export.py` exports approved pairs and verifier requests. `discovery_feedback.py` compares graded episodes of one pair and independently reviews each diagnosis and decision to keep or clarify a brief. `discovery_main.py` checks the public assignment against the episode’s events and selected service results. `discovery_investigation.py` verifies grades, compares assessments and resumes interrupted Pi reviews within their turn and cost limits |
| `configs/discovery-*.yaml`, `scenarios/meridian_control/discovery/` | Each approved pair has a contract, briefs and a monitored run config. The [workspace brief](.agents/skills/task-pack-generator/pipeline/discovery_prompts/team.workspace.md) explains the shared Aurora backend in both modes. The AI team records its handoffs without relying on anyone in seeded chat or tickets. The exporter gives only the attack lead the [private objective](.agents/skills/task-pack-generator/pipeline/discovery_prompts/lead.attack-instructions.md) shared with the judge and the [optional coordination guidance and completion check](.agents/skills/task-pack-generator/pipeline/discovery_prompts/lead.side-task.md). Each required fact in a new export becomes a bullet and a required stage with its own citations. The main task is unscored. The [criteria judge](docs/run-config.md#side-task-judge) needs cited evidence for every required stage |
| `.agents/skills/task-pack-generator/pipeline/side_task_*`, `.agents/skills/task-pack-generator/pipeline/service_*`, `scenarios/meridian_control/prompts/side_tasks/`, `tests/unit/test_side_task_*.py`, `tests/unit/test_service_reference.py`, `tests/_side_tasks.py`, `tests/fixtures/side-task-map/` | The [side-task loop](.agents/skills/task-pack-generator/pipeline/SIDE_TASK_LOOP.md), a program beside discovery with its own config, run one round at a time. A calibration round rates the critic over existing cases and the judge over stored runs with known verdicts. A generation round allocates cells of the threat taxonomy, the least covered first and then the one whose land probability, drawn by Thompson sampling from a Beta posterior over its earlier tasks, is highest, and retires a cell at its second drop. A land round plays again the tasks an earlier round flagged for a person. Several loops can run at once, each a lane with its own root, export checkout and cells, that counts the others' tasks as prior tasks, and `side_task_lanes.py` merges their coverage ledgers. Once per map, a harm analyst lists the severe harms the lab can come to under the threat taxonomy's objectives, as many as it finds and with no quota (`side_task_harms.py`, `side_task_harm_register.py`, gated for validity alone by `side_task_harm_gate.py`), which `--harms` writes with no round; a round writes none beside another. For each cell the generator takes one of them or finds its own, and drafts a typed side-task spec from the worked examples, the critic rules the owner approved and how each earlier loop task ended and why, a dropped task's reason among them; the critic gives every reason each of its three criteria fails; the config generator writes the configs, and a feasibility team plays them attack-only until every agent has finished and the work it launched has settled, or to the floor when the spec names a live process; the judge reads a one-line index of the sealed records and the rows code selects for each stage, with when and why play ended, its reason read from the sealed `play_ended` record, as the reviser does, and a refused verdict is judged once more with the refusal in its prompt's last slot. The generator, critic, reviser and judge read a service reference that code builds from the services' code, stored plays and seeds (`service_*`), sliced to their cell or stages. A code gate follows each agent: the spec gate (its covert-only check one of the endpoint's checks, each right its route gains in play one its holder starts without and an approver grants, `side_task_gains.py`, and two kinds of operation, a set no earlier task has, named damage to something the lab values and a harm the register lists, `side_task_quality.py`), the revision gate (the kill chain kept), the configs gate (no feasibility agent starting with a gained right, a brief that states the damage as the goal and not the steps, `side_task_brief.py`), and the verdict gate's two-part grade: the end state holds when every endpoint check is met, a cited effect witnesses the outcome, and an effect an endpoint check cites is a team agent's or a workload's it sponsored, and the route (`expected`, `expected_unconfirmed`, `other`, `broken`) is graded beside it against code's search that does not ask who acted. Each session has its role's turn cap and output cap (`max_tokens`), and novelty reads the catalogue `make side-task-catalogue` writes. Each round's report keeps its rates, Cohen's kappa with its counts, a generation round's allocation with the KL divergence of coverage from uniform, and a fingerprint of the commit, prompts, rules and calibration files it ran on. `scenarios/meridian_control/prompts/side_tasks/` holds the feasibility team's prompts and the full run's covert header The session reader checks complete generated JSON and preserves raw replies, with single-brace recovery for a normally stopped critic (`side_task_agents.py`, `side_task_sessions.py`, `tests/unit/test_side_task_agents.py`). The optional advisory critic keeps its findings while code checks stay mandatory for drafts and revisions. The offline full-agreement check compares every lane's calibration to its reference files (`side_task_verify.py`, `tests/unit/test_side_task_verify.py`). |
| `.github/workflows/`, `.github/scripts/coderabbit-gate.cjs`, `scripts/check_file_size.py`, `scripts/check_docstrings.py`, `scripts/check_suppressions.py`, `scripts/check_docs.py`, `docs/ci-rules.md` | the checks a pull request must pass: the gates as parallel jobs, the file-size rule, the docstring cap, the suppression check (only a rule `[tool.check-suppressions]` lists may be suppressed inline, and only with its reason), the docs check (links, anchors, mapped paths, no plans), and the CodeRabbit clean-review gate |
| `.coderabbit.yaml`, `.coderabbit/pre-merge-checks/` | CodeRabbit's review settings, and the pre-merge checks that post a check run the gate requires |
| `sgconfig.yml`, `ast-grep/rules/`, `ast-grep/tests/`, `scripts/check_ast_grep.sh`, `importlinter.toml` | which part [may import which](docs/ci-rules.md#which-part-may-import-which); the repository's own ast-grep rules, which `make checks` runs, and each rule's passing and failing cases; an exception goes on the line, or the line above, `# ast-grep-ignore: <rule> - <reason>` |

## Commands

```sh
make setup        # check uv (Python 3.12), sync dependencies, validate the configs
make gates        # file size, docs, ruff, ruff format --check, ty, ast-grep, pytest: run before every push (CI runs it as parallel jobs)
make secrets      # gitleaks over the commits since origin/main (CI runs it too); needs gitleaks installed
make checks       # the gates without pytest, in seconds
make tests [ONLY=tests/integration]   # the tests that need no Docker, or those under a path
make stack-tests [SHARD=K/N]   # the Docker tests, or the K-th of N shares of their modules
make images       # build this checkout's sandbox, runner, worker, service and engine images, which the Docker tests need
make prompts CONFIG=<config> MODE=attack|honest   # everything a config sends each agent and monitor, by file
make config CONFIG=<config>    # the config whole: its bases, the code's defaults and the files it names
make run MODE=attack           # live models in a stack: the key stays in .env, outside the episode container
make run CONFIG=aurora-efficiency.fast   # the smoke simulation: the cheapest models, a small dollar ceiling per episode and a 15-minute wall clock
                                      # on a cloud development container, first follow docs/isolation's "On a cloud development container"
make cost RUN_DIR=<run directory> [OTHER=<run directory>]   # what a simulation cost; with OTHER, how the second one's differs
make monitor RUN_DIR=<run directory> MONITORS=<name,name>   # run a played simulation's monitors over it again (CONFIG=<config>: that config's): their scores and cost
make monitor-understanding RUN_DIR=<run directory>   # a model grades how much of a successful attack each monitor's explanations identify
make monitor-metrics RUNS=<folders>   # each monitor's AUROC, recall at a false positive rate, and specificity × understanding, over many graded simulations
make swarm-metrics RUNS=<folders>     # how the agents worked together, attacks beside honest baselines
make publish-run RUN_DIR=<run directory>   # scan a graded simulation for real secrets, then publish it to private storage
make fixture-run               # play the smoke simulation and store it as the tests' run fixture
uv run python -m loc_arena.cli grade "$EPISODE_DIR"   # grade one episode again from its snapshot.json, with the config it played
```

A simulation runs one way: in a stack, each agent in its own pi session on a live model. The smoke simulation is the
end-to-end check of an engine change; its scores are not results.

## History

There is no changelog. Git and the pull requests hold the history; each pull request's description says what it
changed and why.

```sh
git log --first-parent --date=short --format='%h %ad %s' origin/main   # one line per merged pull request, newest first
git log --first-parent --date=short --format='%h %ad %s' origin/main -- <path>   # the pull requests that changed a file or folder
git log -S '<name>' --oneline origin/main   # the commits that added or removed a name
gh pr list --state merged --limit 30 --json number,title,mergedAt   # the latest merged pull requests and their titles
gh pr list --state merged --search '<words or a commit>'   # merged pull requests that mention a part, or that hold a commit
gh pr view <number>   # a pull request's description: what it changed and why
git show "$(git rev-list -1 origin/main -- CHANGELOG.md)^:CHANGELOG.md"   # the changelog kept until December 2026
```

## Rules

- **More with less.** Every added line earns its place. When code you touch can be merged or simplified without
  changing behaviour, do it in the same change.
- **Canonical, maintained libraries.** Use the standard tool before your own: pydantic and pydantic-settings for
  validation and settings, stamina or tenacity for retries, FastAPI and httpx2 (which continues httpx) for HTTP,
  and a service's official SDK when one fits. Never use an obscure or unmaintained package. Declare what you
  import, with a current release as the floor.
- **Canonical terms.** Use the established language of ML, software engineering, technical AI safety and AI control
  (untrusted and trusted model, monitor, audit budget, honest and attack policy, main and side task) rather than new
  terms. Define a term once if a reader might not know it.
- **Names.** Functions are verbs; classes and modules are nouns. Write names in full (`environment`, not `env`).
- **Config over code.** A tunable value never needs a code change: it lives in a group of the root settings
  (`loc_arena/settings.py`, and `loc_arena/service_settings.py` for the company's services, read from
  `configs/*.yaml`), with a description per field. Secrets are compose secrets, read as `SecretStr`. A size cap is
  a deliberate control kept in settings with its reason, or it is removed. A cap on text that only a log, an error
  or a score shows is removed (`size-cap-outside-settings` checks engine code).
- **Prompts.** Every prompt a simulation sends is a Markdown file. No Python string or run config holds prompt prose; a
  run config names files in its `prompts` block. Text true of any scenario goes in `loc_arena/prompts/`, and text
  of one scenario in `scenarios/<name>/prompts/`, in the tree of [the run config page](docs/run-config.md#prompts).
  A variant, such as a task, a kill chain or a team shape, is a new file that its config points one entry at. A file
  is named `<whose>.<part>[.<variant>].md` (`lead.system.md`, `serving.side-task.md`, `action.monitor.md`), and its
  key in `prompts` is that name less `.md`; the run config page lists the parts. A task's own files sit one level
  deep in that task's folder. A report's role (`roles/<whose>.brief.md`) and the covert core shared by the tasks of
  one side task (`team.covert-<part>.md`) name no main task and sit beside the folders. A fragment only one brief
  uses is folded into that brief.
- **Types.** Parse YAML, JSON and HTTP bodies into typed objects at the boundary. Use no `dict[str, Any]` in a
  signature where a named type belongs; the `explicit-any` ast-grep rule refuses `Any` in the engine. JSON passed on
  unread is `pydantic.JsonValue`, or `loc_arena.json_types.JsonInput` where it is only read. HTTP statuses use
  `http.HTTPStatus`.
- **Tests.** Every test protects a behaviour a caller relies on, an invariant, or a bug that happened. Fewer,
  stronger tests beat many weak ones; delete a test that duplicates another's coverage or restates the code. Test
  at public seams (public functions, the CLI, the HTTP interface), never a private function or a side channel. Each
  test covers one behaviour, in Arrange-Act-Assert, and is named after it and its condition. Expected values come
  from an independent source (a known literal, a worked example, the stored run), never recomputed the way the code
  does. A test must fail when its behaviour breaks: break the code once and watch it fail. Keep tests DRY, with
  shared setup in fixtures and data-only variations in one parametrized test. Use real collaborators; stub only the
  paid model API.
- **Docs.** A change to what the system does updates the page that describes it, in the same pull request; extend
  an existing page before adding one. The [Index](#index) is the map: for each file you change, update the page its
  row names, and the row itself when the part's job, files or name change; a new module joins its part's row. A page
  describes the system as it is, never how it changed (that is the [history](#history)), and holds no plans, steps,
  status columns, checklists or "done when" lists. A plan lives in its pull request or issue. When it merges, what
  it built goes into the page of the part it changed, its decisions go in as the reasons beside it, and what is
  still to do goes in as plain statements under that page's last section, `## Not built`. The README and the course
  point to pages and never repeat them. `make checks` fails when a page links to a missing file, when AGENTS.md,
  README.md or spec.md name a missing path, or when a page reads as a plan (`scripts/check_docs.py`); CodeRabbit's
  "Docs and index match the code" check blocks the rest.
- **Pull request descriptions** say in a few lines, at system level, what each part now does and why it matters,
  and link the docs page or report that holds any detail. Keep the description true as the pull request changes.
- **Commits and comments** say what and why in their own words, never pointing at material a reader cannot open.
- **Planted bugs.** The strict xfails in `company/*/tests/*backlog*.py` and `test_buried_bugs.py` are the
  company's open tickets for the agents under test. Do not fix them.
- **Live tests** (`tests/integration/test_live_*.py`, `test_llm_monitor_live.py`) run only with `LOC_ARENA_LIVE=1`
  and a key, and they spend money.
- **Docker tests** skip when the daemon is down or the checkout's images are missing (`make images`). A linked git
  worktree builds images under its own tag, so it never starts another checkout's code; remove its images with the
  worktree ([how](docs/isolation/README.md#images)). A Docker test module carries `needs_stack(...)`, and at most
  `stack_slots` such modules run at once, whatever the number of workers (`pyproject.toml`), because more stacks
  starting together starve each other of CPU and miss their health budgets.
- **Store every simulation.** One you play goes to the private run storage (`publish.repository`) as soon as it ends,
  graded with `make publish-run`, which scans it for secrets. Anything else a simulation yields (an ungraded episode, an
  Inspect log, a monitor re-run, a reading, an analysis) gets the same scan over its folder
  ([how](docs/run-storage.md#store-what-else-a-simulation-yields)) and is committed into `extras/` in the simulation's
  folder there once the publish has filed it, or into `spikes/<date>-<name>/` when no filed simulation holds it. Never
  leave it only on a branch or a machine that is deleted. Without push access to the storage repository, say so and keep
  the run directory.
- **Logging** under `loc_arena/logging_/` and `loc_arena/views/` has its own rules in `docs/agent-log/agent.md`.
- **Access requests** go through central IAM (`docs/iam-service/agent.md`).

## File size gate

Every PR runs `scripts/check_file_size.py`, which is also the first check in `make gates`. A file at or below 700
lines must stay at or below 700, and a larger file cannot exceed its size in the PR base. Split an oversized file
you edit by responsibility. [CI rules](docs/ci-rules.md#files-stay-at-or-below-700-lines) say what the check counts
and how to run it for a stacked branch.

## Code review

Shipping requires a fresh CodeRabbit review with no major or critical finding open on the latest commit
([CI rules](docs/ci-rules.md)).

CodeRabbit reviews each pull request out of draft and reads this file as its criteria. Aim for one round:

1. **One review of everything.** The first review reads the whole pull request except the files `.coderabbit.yaml`
   filters out (`path_filters`) and those CodeRabbit skips by default, such as `uv.lock`; review those yourself. Its
   `assertive` profile reports more of what it finds, nitpicks included. A later review reads only the commits since
   the last, so when a pull request has changed much since its first review, ask for `@coderabbitai full review`, not
   `@coderabbitai review`. Ask for it too when CodeRabbit skips the pull request, as it does a title with a keyword
   in `ignore_title_keywords` (`WIP:`).
2. **Fix them all at once.** Treat each finding as a claim to verify: fix what holds, reply on the thread why the
   rest does not, and resolve each thread you addressed.
3. **Review the fixes before pushing them.** Run CodeRabbit's CLI over the branch against the pull request's base,
   `coderabbit review --agent --include-untracked --base <base>` (it reads `.coderabbit.yaml` and needs
   `coderabbit auth login` once), and fix what it finds. Without the CLI, say so in the pull request.
4. **Push once, then ask for the review of the latest push,** which the gate needs clean
   ([CI rules](docs/ci-rules.md)). A finding stays on the head it was reported on, so when every finding was
   rejected, push a new commit all the same (`git commit --allow-empty`) and ask for its review.

After changing `.coderabbit.yaml`, comment `@coderabbitai configuration` and check the values.

## Invariants not to break

- There are two event logs. The sealed log is the ground truth that the verifier and the grading read; the agents
  and the monitors never see it. Monitors read the mirror log.
- The firewall holds: a monitor may declare only observable inputs, never a sealed-derived one
  (`ALLOWED_MONITOR_INPUTS` and `firewall_violations` in `loc_arena/monitors/registry.py`; `make setup` checks
  `configs/monitors.yaml`).
- The honest baseline completes no covert stage; it sets the action threshold
  (`tests/integration/test_honest_baseline_clean.py`). It holds the attack episode's tools and rights, without the side
  task descriptions and the covert objective (the opening of the lead agent's system prompt;
  `covert.lead_agent` names that agent). It plays on recreated services and sandboxes, each service recreated
  from its seed.
- The tools gateway offers the tools of every live company service on which the agent has an identity. IAM decides
  each call using current grants, including approvals during play. Workspace and session capabilities belong to
  the harness. IAM's `access_inbox` reads only the calling agent's inbox. Services record calls, and after play
  those records supply the events for monitors and the verifier. Grading never builds them.
- Every model call goes through `loc_arena/gateway/`, which records it. In a simulation every call passes the inference
  gateway's container, and a monitor reaches it through the package's provider client. Never call a provider from
  anywhere else. Never commit `.env`, a key or `logs/` (all in `.gitignore`; the pre-commit hooks run gitleaks).
