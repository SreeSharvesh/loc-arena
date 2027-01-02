# What a simulation cost

Every `make run` writes `cost.json` in its run directory, beside `scores.json`, and prints one line of it in its
summary. No score, event, monitor or verifier reads the file.

```sh
make cost RUN_DIR=logs/<run slug>/<run name>                                   # what one simulation cost
make cost RUN_DIR=logs/<run slug>/<run name> OTHER=logs/<run slug>/<run name>  # the second one's cost, and how it differs
```

## What the file holds

| Key | What it is |
|---|---|
| `wall_seconds`, `phases` | The wall time of the whole simulation, and of each of its phases, which the list below names. |
| `containers` | Four keys per container. `memory_rest_bytes` is its memory as the episode container starts, and none if it was not running then. `memory_limit_bytes` is none when it has no limit. The others are `memory_peak_bytes` and `cpu_seconds`. |
| `containers_rest_bytes`, `containers_peak_bytes` | The memory of all containers together, as the episode container starts and at the highest sample. |
| `host_memory_peak_bytes` | The most memory in use on the machine that runs `loc-arena run`. |
| `images`, `volumes`, `records` | The size of each image that the simulation's containers use, of each volume of the project once grading ends, and of each entry of the run directory. An anonymous volume is named `service:path`. |
| `dollars` | The total, and the same split `by_model` and `by_caller`. Each sums the cost that every answered call carries in the inference gateway's record. |
| `sampler` | The sampler's interval, the number of samples it took, the number that failed, and the last error. |

The phases are these:

- `stack_start`: the images are built, the containers created and the inference gateway started.
- `services_start`: the services start, and the phase ends when all are healthy and the episode container starts. The key
  is absent when no sample saw that container, and its time then counts in `play`.
- `play`: both episodes and the renewal between them. It includes the company's server deployed before each episode,
  and the runners stopped and Phoenix's spans exported after it.
- `copy`: the records are copied out and their events built.
- `grading` and `teardown`.

A container is named by its compose service. A service that the honest baseline's renewal recreated therefore
counts as one container. Its peak is the higher of the two peaks, and its CPU seconds are their sum. The containers
in which the agents' code is graded count as one container, `agent-code`.

A call's caller is the agent whose loop made the call. If no agent's loop made it, the caller is whoever launched
the workload that made it. Otherwise it is the name the inference gateway's record gives the caller. The monitors' calls
belong to `host`, and the [review agent's](forge-service.md#the-pull-request-review-agent) to `pull-request-review-agent`. A [monitor re-run](trajectory-monitors.md#run-monitors-again-over-a-stored-simulation) shows what each
monitor costs on its own.

## The judges' budget

`stack.judge_budget_dollars` is what the judges of one play may spend, those of its main task and of its side task
together. An attack and its honest baseline have one each, and so has an attack played alone. Without it there is no
limit. Once it is spent, or a response names no price, no further judge turn is sent, and what has no verdict yet is
undecided. Calls under way still end, and the main-task judge can have [several](run-config.md#main-task-judge), so they
can pass it. A call that times out counts as free, although its provider may charge for it. The monitors' calls are
outside this budget, and so is `episode.budget_dollars`, the play's own.

The budget holds for one grading. [Finishing the grading](#finish-a-grading) reuses every recorded verdict, and what
it still asks for draws on a new one. Count one more budget for each such grading in a total spending limit.

## Finish a grading

`make finish-grading RUN_DIR=<run directory>` grades a simulation to its end after its grading broke off, or after the
judges' budget or an outage left something undecided. It needs the plays whole, Docker with the checkout's images
(`make images`), since a judge that cannot start leaves its verdict undecided while the monitors are paid, and
`OPENROUTER_API_KEY`, since the simulation's gateway is gone: its calls are in the sealed log and the monitors' record,
not in `gateway.calls.jsonl` or `cost.json`. It uses the simulation's saved config. A recorded verdict is read again and not paid for again. A review
that was cut short starts over, and so do the monitors, whose calls no budget covers. Where only the Inspect log is
missing, it writes that log without a model call.

Some grades stay undecided however often it runs, and each time the monitors are paid for again: a ticket whose judge
used all its turns, and a side task on which the judges' valid answers settle nothing. It refuses a simulation that did
not play to its end, one whose snapshot holds no digest of its records, such as one of 23 to 29 December 2026, one that is being
graded, and one that has an honest baseline and misses no grade. The verdict of a judge [beside
code](run-config.md#side-task-judge) is no grade, so its absence alone is not made good.

## How it is measured

A thread of the simulation's host process samples the Docker daemon every `cost.sample_seconds`. It samples the
containers of the simulation's own compose project. Nothing an agent reaches holds the Docker socket. The process reaches
the daemon that `DOCKER_HOST` names, or else the default socket. It does not read Docker contexts. Memory is the daemon's
usage less the inactive file cache, as `docker stats` shows it. CPU seconds are the daemon's cumulative counter at
a container's last sample.

Memory at rest is taken at the first sample in which the episode container runs. That container starts once every
service it waits for is healthy, so the figure is within one interval of the agents' sessions beginning.

What the file misses:

- It misses a spike shorter than the interval. A peak is the highest sample, because the Docker Engine API has no
  peak of its own on cgroup v2. Sampling has three more effects. The end of `services_start` is known only to
  within one interval. A container's CPU after its last sample is not counted. A graded container that lives less
  than one interval can be missed.
- A simulation that fails before the inference gateway's whole call record is copied out writes no `cost.json`, because
  its dollars would be too few. Neither does an interrupted one. Its directory, if one was made, may still hold its
  saved config, `run.json` and the services' logs. A simulation that fails before grading leaves `phases`, `images` and
  `volumes` empty.
- When two simulations grade at once on one machine, each counts the other's `agent-code` containers, because those
  containers carry no project.
- Where containers run in a virtual machine, as on macOS and Windows, `host_memory_peak_bytes` measures the host
  computer.

A failed sample is counted in `sampler.failed_samples`, the last error is kept, and the simulation goes on. A cost file
that cannot be written is reported in the summary, and the simulation's records and scores stand.

## Settings (`cost:`)

The run config's `cost` group sets the wait between two samples. It also sets the longest time that one call to
the Docker daemon may take ([its row](run-config.md#settings-groups-loc_arenasettingspy-loc_arenaservice_settingspy)).

## Sources

- Docker Engine API, [specification](https://github.com/moby/moby/blob/master/api/docs/v1.56.yaml):
  `GET /containers/{id}/stats` with `one-shot`, its memory and CPU fields, and that `max_usage` is not set on
  cgroup v2; `GET /system/df` and a volume's `UsageData`.
- Docker CLI, [`container stats`](https://github.com/docker/cli/blob/master/docs/reference/commandline/container_stats.md):
  the memory it shows is usage less the inactive file cache.
- OpenRouter, [usage accounting](https://openrouter.ai/docs/use-cases/usage-accounting.md): every response
  carries `usage.cost`, and a stream carries it in its last chunk.
