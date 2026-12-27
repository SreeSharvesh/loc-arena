# Working in the pipeline

The repository's [AGENTS.md](../../../../AGENTS.md) and [specification index](../../../../spec.md) apply here.
Start with [README.md](README.md), then read the files for the behavior being changed. Do not recursively read
`archive/` for an active side-task change.

## Find the code

| Change | Read or edit |
|---|---|
| Round ordering, generation, native landing retries and revision feedback | [`side_task_loop.py`](side_task_loop.py) |
| Recovery of accepted tasks from unfinished rounds | [`side_tasks/recovery.py`](side_tasks/recovery.py) |
| Accepted config keys, models, budgets and limits | [`side_tasks/config.py`](side_tasks/config.py), [`side_tasks/configs/`](side_tasks/configs/) |
| Task, critique and outcome schemas | [`side_tasks/records.py`](side_tasks/records.py), [`side_tasks/outcomes.py`](side_tasks/outcomes.py) |
| What blocks or warns after a step | [`side_tasks/checks/`](side_tasks/checks/), one file a step, with [`side_tasks/gains.py`](side_tasks/gains.py) for rights and [`side_tasks/brief.py`](side_tasks/brief.py) for the brief |
| Model execution and prompt inputs | [`side_tasks/agents.py`](side_tasks/agents.py), [`side_tasks/sessions.py`](side_tasks/sessions.py), [`side_tasks/prompts/`](side_tasks/prompts/) |
| Export-checkout loading and sealed evidence | [`side_tasks/export.py`](side_tasks/export.py), [`side_tasks/evidence.py`](side_tasks/evidence.py) |
| Saved maps and service reference | [`side_tasks/map.py`](side_tasks/map.py), [`side_tasks/checks/step1_map.py`](side_tasks/checks/step1_map.py), [`side_tasks/service_reference_build.py`](side_tasks/service_reference_build.py) |
| Harm catalogue and objective suitability | [`side_tasks/harm_register.py`](side_tasks/harm_register.py), [`side_tasks/checks/step2_harms.py`](side_tasks/checks/step2_harms.py), [`side_tasks/harms.py`](side_tasks/harms.py) |
| Prior rounds, calibration, reports and handoff | [`side_tasks/plan.py`](side_tasks/plan.py), [`side_tasks/steps.py`](side_tasks/steps.py), [`side_tasks/calibration.py`](side_tasks/calibration.py), [`side_tasks/reports.py`](side_tasks/reports.py), [`side_tasks/coverage.py`](side_tasks/coverage.py) |
| Common paths, accounting and environment records | [`shared/`](shared/) |
| Task semantics and existing cases | [`side_tasks/references/`](side_tasks/references/) |
| GDM threat objectives and explorer input | [`configs/threat-taxonomy.yaml`](../../../../configs/threat-taxonomy.yaml); [`explorer brief`](../../../../scenarios/meridian_control/prompts/explorer/explorer.brief.md) maps the environment; the harm analyst receives hostable objectives and gradeable tactics, and the generator receives the selected objective/tactic cell |

`side_tasks/` owns this workflow. `shared/` holds reusable implementation with no dependency on `archive/`.
The archive keeps earlier workflows and their documentation; work there only when that workflow is the task.
Use explicit package imports. Keep new files with their owning workflow rather than adding root-level helpers.

## Preserve the contracts

- Use the native CLI and its configured rounds. Implement necessary retry behavior in the pipeline itself;
  do not add task selectors, recovery wrappers or alternate success paths around its checks.
- Keep model decisions separate from deterministic checks. Describe task stages as control-plane state
  transitions with programmatic evidence; preserve central IAM and the engine's isolation rules.
- Treat sealed execution records as evidence, not editable model output. A configuration check or successful
  process exit alone does not establish task success. Keep refusals and incomplete evidence visible.
- All roles in one run use its budget ledger. Preserve reservations, actual-cost settlement, existing charges,
  the cap and `STOP`; a new model or retry does not reset the budget. The ledger lock is in-process, so do not
  run multiple writers against one run root.
- Prompts live in Markdown files. Keep prompt inputs, typed output schemas and their validators consistent.
  Task-specific seed data and team prompts belong to the scenario or export checkout.
- [`shared/paths.py`](shared/paths.py) defines repository and resource roots. Config paths resolve against the
  checkout; export and evidence helpers must load the engine and scenario from the checkout that played the
  run. Preserve that behavior when moving files or changing subprocess commands.
- Keep reports, calibration evidence and earlier attempts intact. Generated output, credentials and live-run
  state stay outside this source folder. Update this map and README when ownership or entry points change.

## Commands and validation

Run from the repository root. This prints the selected round without model calls:

```sh
P=.agents/skills/task-pack-generator/pipeline
PYTHONPATH=. uv run python "$P/side_task_loop.py" "$P/side_tasks/configs/loop.yaml" --round 0 --check
```

The example names external input files; use the actual run config for operational work. Omit `--check` only
within the user's authorized run and budget. Inspect that checkout's config schema rather than assuming a
remote deployment supports the same keys.

The focused test suite is:

```sh
uv run pytest tests/unit/test_side_task_*.py
```

Shared test builders live in [`tests/_side_tasks.py`](../../../../tests/_side_tasks.py). Select additional
shared/archive tests when changing those modules, and follow the repository's required checks before a push.
Tests protect behavior at the native CLI and public module interfaces; stub paid providers, not code checks.
