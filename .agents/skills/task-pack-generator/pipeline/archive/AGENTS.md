# Archived generation workflows

This folder preserves the earlier pack, discovery and study implementations and their historical
[manual](README.md). The current side-task entry point is [`../side_task_loop.py`](../side_task_loop.py).

Read or change these files only when the requested work concerns an archived workflow. Active `side_tasks/`
and `shared/` code must not import this folder. Reusable behavior belongs in `shared/` with focused tests;
keep workflow-specific prompts, configuration and orchestration here.

The [pipeline guidance](../AGENTS.md) and repository rules still apply. Preserve recorded behavior and existing
checks when maintaining an archived workflow; archival status does not permit skipping authorization,
isolation, evidence or budget controls.
