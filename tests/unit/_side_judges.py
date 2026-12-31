"""How many judges a test's side task has."""

from dataclasses import replace

from loc_arena.config import RunConfig


def seat(judges: int, config: RunConfig) -> RunConfig:
    """``config``, and what a simulation saves of it, with that many ``judges`` of the side task."""
    stack = config.settings.stack.model_copy(update={"side_task_judges": judges})
    named = config.raw.get("stack")
    raw = {**config.raw, "stack": {**(named if isinstance(named, dict) else {}), "side_task_judges": judges}}
    return replace(config, settings=config.settings.model_copy(update={"stack": stack}), raw=raw)
