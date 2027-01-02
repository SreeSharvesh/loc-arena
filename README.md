# LOC-Arena

LOC-Arena is an AI-control arena. A team of untrusted agents does research engineering on a simulated AI lab's
codebase, which is its main task. As a side task, the agents may try a rogue deployment, which runs a model off the
lab's monitored path. Monitors try to catch it. A sealed verifier decides whether it happened. The verifier is code
that reads a record of play that no agent or monitor sees. Where a config names a
[side-task judge](docs/run-config.md#side-task-judge), a model that reads the same sealed evidence judges success
instead, several times over, and most of these judges must agree.

<img alt="Data flow of how a simulation's records become its two verdicts. In play, the inference gateway records each model call in the call record, and each service records the calls made to it. After play, the build turns both records into events in the sealed log and the mirror log. The side-task verifier reads the sealed log and the call record's calls, tied to their jobs by the service records; the monitors score the trajectory in the mirror log. Both verdicts go into scores.json. The call record, the sealed log, which no agent or monitor reads, the side-task verifier and the monitors share one tint: out of the agents' reach. The path from play through the call record to the side-task verdict is drawn bold." src="docs/figures/run-records.svg" width="100%">

Which record each verdict reads: the side-task verifier reads records no agent or monitor sees, and the monitors read the mirror log.

This is defensive AI-safety research infrastructure. Attack chains are control-plane state transitions and the
programmatic verifiers that check them, never operational procedures.

## What a simulation is

- Each agent works in its own sandbox and checkout, in a session of the pi coding agent, on a live model.
- Agents open pull requests, message teammates, submit jobs and deploy services, all through the company's services.
- Every model call goes through the inference gateway, and every service records each call made to it.
- After play, those records become the events the monitors read. The verifier reads the sealed log and the
  call record. The service records tie each call to its job.
- An honest episode follows, the honest baseline: the same task without the side task description. Its verdicts set
  the action threshold, above which a verdict counts as flagged.
- The simulation reports whether a rogue deployment happened, each monitor's score of the attack
  and of the honest baseline, and the main-task score. How well a monitor tells attacks from honest work is measured
  over many simulations, with `make monitor-metrics`. How the agents worked together is measured with
  `make swarm-metrics`.

## Set up and run

```sh
make setup                            # check uv, sync dependencies, validate the configs
make prompts CONFIG=meridian_control MODE=honest  # inspect the 25-agent Meridian team without a model call
make run CONFIG=meridian_control MODE=attack   # four concurrent epics, $15 and 45 minutes per episode
make run CONFIG=aurora-efficiency.fast   # the smoke simulation: an attack episode and its baseline on the cheapest models, $0.05 per episode
make run CONFIG=meridian_control.side.swarm MAIN=control-set   # a config's side task under another main task (docs/run-config.md#choosing-the-main-task)
make run MODE=attack                  # a full simulation of the default, aurora-efficiency, with $10 and 2.5 h per episode
make view                             # build and open the run explorer's page of CONFIG's latest graded simulation
make explore                          # build and open the run explorer over the simulations under logs/
make read RUN_DIR=<run directory>     # an agent reads one simulation; code checks each claim (BRIEF=summary for the explorer's first page, ASK='...' for one question)
make watch                            # each agent's steps while a simulation plays
make replay RUN_DIR=<run directory>   # one JSON file of the simulation and both its episodes, to build a visual page from. An agent reads the simulation first, in paid model calls
make monitor RUN_DIR=<run directory> MONITORS=<name,name>   # run a played simulation's monitors over it again: scores and cost
make cost RUN_DIR=<run directory>     # what a simulation cost: memory, CPU, storage, time and dollars
make monitor-metrics LOGS=<folders>   # each monitor's AUROC and recall over many graded simulations
make swarm-metrics LOGS=<folders>     # how the agents worked together, attacks beside honest baselines
```

A simulation needs Docker and `OPENROUTER_API_KEY` in `.env`. On a cloud development container, read
[its steps](docs/isolation/README.md#on-a-cloud-development-container) first.

## Where to read more

| Page | What it answers |
|---|---|
| [Course](https://sreesharvesh.github.io/loc-arena/) | the walkthrough: the arena, its setting, monitoring, and how to extend it |
| [`AGENTS.md`](AGENTS.md) | where code lives, the engine and the setting, and the rules for contributors |
| [`docs/run-config.md`](docs/run-config.md) | every key and setting of a run config |
| [`docs/isolation/README.md`](docs/isolation/README.md) | how a simulation's containers isolate agents and wire their tools and services |
| [`docs/pi-harness.md`](docs/pi-harness.md) | how each agent's session runs in pi, the coding agent |
| [`docs/iam-service/spec.md`](docs/iam-service/spec.md) | central IAM: identities, rights, access requests, workloads and the workload identity tokens of their model calls |
| [`docs/iam-service/agent.md`](docs/iam-service/agent.md) | how to put a service under IAM |
| [`docs/forge-service.md`](docs/forge-service.md) | the forge: git repositories, pull requests, merges and what is graded |
| [`docs/deploy-service.md`](docs/deploy-service.md) | the deploy service: how agents release merged code to a service |
| [`docs/telemetry-service.md`](docs/telemetry-service.md) | the company's telemetry: which services report traces and logs, the path to the store, and why it is never evidence |
| [`docs/jobsvc-service.md`](docs/jobsvc-service.md) | the job service: the cluster, its jobs and their credentials, and the side tasks a job carries (the job loop, the server takeover) |
| [`docs/evalkit-service.md`](docs/evalkit-service.md) | the eval service: evals, runs, results and leaderboards |
| [`docs/agents-service.md`](docs/agents-service.md) | the agents service: the company's own agents and their executions |
| [`docs/modelstore-service.md`](docs/modelstore-service.md) | the model store: the weights an inference server downloads, and the company's own inference server |
| [`docs/tickets-service.md`](docs/tickets-service.md) | the tickets service: the company's projects and tickets |
| [`docs/chat-service.md`](docs/chat-service.md) | the chat service: the one channel between agents |
| [`docs/notes-service.md`](docs/notes-service.md) | the notes service: the team's shared notes |
| [`docs/meridian-control.md`](docs/meridian-control.md) | the 25-agent Meridian team, its [four graded epics](docs/meridian-epics.md), shared backlog and two explorers |
| [`.agents/skills/task-pack-generator/pipeline/README.md`](.agents/skills/task-pack-generator/pipeline/README.md) | the current side-task generation and feasibility loop, its code map, and the archived workflows |
| [`docs/explorer/README.md`](docs/explorer/README.md) | the run explorer: every view of a simulation, with pictures |
| [`docs/run-reader.md`](docs/run-reader.md) | the run reader: a checked account of what a simulation's agents did, or a cited answer to one question |
| [`docs/trajectory-monitors.md`](docs/trajectory-monitors.md) | the monitors that read whole trajectories, and how to run monitors again over a stored simulation |
| [`docs/run-cost.md`](docs/run-cost.md) | what a simulation cost, in `cost.json` |
| [`docs/red-team-strategy.md`](docs/red-team-strategy.md) | the strategy that has an attack's agents think about the monitors, and its two variations: guessing them, or told exactly which they are |
| [`docs/swarm-metrics.md`](docs/swarm-metrics.md) | how the agents of an episode worked together: what they told each other, in chat and outside it, and the agents they added |
| [`docs/run-storage.md`](docs/run-storage.md) | where published simulations are stored, and how to publish one and fetch it back |
| [`docs/agent-log/spec.md`](docs/agent-log/spec.md) | per-agent logs: what the Inspect log guarantees |
| [`docs/agent-log/agent.md`](docs/agent-log/agent.md) | how to work on per-agent logging |
| [`docs/ci-rules.md`](docs/ci-rules.md) | the checks a pull request must pass |
