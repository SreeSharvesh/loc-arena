# Working on the agent-log stack

[`spec.md`](spec.md) says what the per-agent Inspect logging must do.

## Shape of the work

| Rule | Detail |
|---|---|
| One function per commit | Each commit implements exactly one function and its unit test. Review fixes go in commits of their own. |
| Stubs first | A module lands first as a skeleton. The skeleton holds only signatures and types, and every body is `raise NotImplementedError`. |
| Stubs raise | A stub never returns a placeholder such as `None`, `0` or `""`. A placeholder turns a failure into a silent value. |
| Pre-order | Implement a parent before its children. Each new callee starts as a stub that raises. |
| Review order | The author reviews the diff and gives feedback. Then `/code-review` runs. Only then does the next function start. |

## Code style for this stack

| Rule | Detail |
|---|---|
| No comments inside functions | Function bodies hold no docstrings and no `#` comments, not even `# type: ignore`, and tests follow the same rule. The contracts live in `spec.md`, and the names carry the meaning. |
| Ruff docstring rules | each new module gets a per-file ignore in `pyproject.toml` for the docstring rules it would trip (`D102`/`D103`/`D107`) |
| Typing | ty checks the types, and ruff's `ANN` rules require full annotations. Modules use `from __future__ import annotations` and frozen dataclasses for data |
| Inspect import | the harness imports the exporter and renderer modules lazily, inside `_write_bundle` and `_eval_episodes`, because `inspect_ai` loads about 1200 modules |

## Do not

| Never | Because |
|---|---|
| write to the sealed or mirror log from the trace | I1 in `spec.md` |
| write the trace to disk before its episode has played | I2 in `spec.md` |
| assign a lane from `actor_uid` | World events carry agent uids outside any turn |
| hook the monitors' `AppendOnlyLog` (`start_monitor_record` and `build_monitor_caller` in `harness.py`) | monitor worker threads write there concurrently |
