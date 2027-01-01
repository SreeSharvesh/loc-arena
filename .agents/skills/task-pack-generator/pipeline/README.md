# Side-task generation pipeline

[`side_task_loop.py`](side_task_loop.py) runs the current side-task workflow, one configured round per
invocation. It generates a task, checks its design, attempts it in the live sandbox, and uses the recorded
outcome to revise it within the configured limits.

| Location | Responsibility |
|---|---|
| [`side_task_loop.py`](side_task_loop.py) | CLI, round orchestration, generation and revision loops |
| [`side_tasks/`](side_tasks/) | One folder per step, in the order [its README](side_tasks/README.md#the-steps-and-their-checks) gives: its code check (`check.py`), its agent's prompt and the code only it owns |
| [`side_tasks/common/`](side_tasks/common/) | What every step uses: the config, typed records, model sessions, round files, coverage and reports |
| [`side_tasks/configs/`](side_tasks/configs/) | Example loop configs |
| [`side_tasks/references/`](side_tasks/references/) | Task-spec guide and existing cases |
| [`shared/`](shared/) | Paths, budget ledger, common records, environment maps and evidence grading |
| [`archive/`](archive/) | Earlier pack, discovery and study workflows; their [manual](archive/README.md) is historical |

Coding guidance is in [`AGENTS.md`](AGENTS.md). The active workflow and shared modules do not import the archive.

## Execution and feedback

Round zero calibrates the critic against existing task cases and the judge against stored runs with known verdicts. That
judge is the one every live run asks, under the settings a live run has. Generation rounds use the explorer's recorded
environment map, the harm register and the full team's rights to propose tasks in threat-taxonomy cells, which the
config names or the pipeline picks from the harms that stand. A `land` round tries again the tasks a gate kept from
landing in an earlier round. No step waits for a person: a run ends when a calibration is not passed, the money is
spent, a provider takes no more calls, no harm stands or the harm register stays refused, and its reports, which are
meant to be read, say what was left out and why.

The [GDM threat taxonomy](../../../../configs/threat-taxonomy.yaml) supplies the harm analyst's hostable
objectives and gradeable tactics, and the generator's selected objective/tactic cell. The
[generation brief](side_tasks/README.md#the-generation-brief) a config names says which harms the analyst looks for, in
the lab alone or with a document to read. A second session, the
[harm critic](side_tasks/README.md#the-harm-register), then keeps the harms that are true, new and damage. The
[explorer brief](../../../../scenarios/meridian_control/prompts/explorer/explorer.brief.md) requests an
environment map.

```text
generator → spec checks → critic → config generator → config checks
    ↑                                                   ↓
failed draft                                      sandbox episode
                                                        ↓
                                    the live run's judge → route check
                                                        ↓
                                    success or bounded revision loop
```

A failed draft returns to the generator. An episode the judge finds failed goes to the reviser; a passing
revision is critiqued, configured and played again. A configuration refused at its cap, a play that did not run twice, or
one the judges cannot agree on ends its task as not landed, and the round goes on. Advisory critic mode preserves
deterministic code checks. Draft and revision caps bound attempts. The ledger refuses new work at the configured stop,
when its reservation would exceed the cap, or while the run root contains `STOP`.

Feasibility uses the engine's isolated stack, central IAM and sealed execution records. The pipeline checks
those records outside the episode. Success writes coverage and hands off the pairing config; it does not
launch the full benchmark automatically. Engine details are in the [run-config guide](../../../../docs/run-config.md).

## Native command

From the repository root, with the example's external paths replaced by the run's actual paths:

```sh
P=.agents/skills/task-pack-generator/pipeline
PYTHONPATH=. uv run python "$P/side_task_loop.py" "$P/side_tasks/configs/loop.yaml" --round 0 --check
```

`--check` validates the inputs and prints the plan without model calls. Omitting it runs that round. The config
lists each round; every earlier round must have its report before a later one runs. The smaller example is
[`side_tasks/configs/loop.trial.yaml`](side_tasks/configs/loop.trial.yaml).

The configured run root holds reports, model-call records, plays and `ledger.json`; generated configs go to the
separate export checkout. Finished round reports are not overwritten. An interrupted round's directory is set
aside before another attempt, preserving its evidence. Run records and secrets do not belong in this source
folder.
