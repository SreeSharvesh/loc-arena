"""The seats of the side-task judges: which role, and so which model with which settings, each one plays."""

import re
from collections.abc import Mapping
from dataclasses import replace

from loc_arena.config import ModelsFile, ModelSpec, ProviderPreferences, RunConfig

type Models = Mapping[str, ModelSpec]  # by role
type Providers = Mapping[str, ProviderPreferences]  # by model


def list_seats(judges: int) -> list[str]:
    """How the name of each of ``judges`` judges ends, and that of its role: the first's adds nothing."""
    return ["", *(f"-{number}" for number in range(2, judges + 1))]


def find_seat_role(models: Models, role: str, seat: str) -> str:
    """The role of the judge at ``seat``: one of its own if ``models`` has it, else the first judge's."""
    return own if (own := f"{role}{seat}") in models else role


def find_panel_problem(models: Models, role: str | None, judges: int) -> str | None:
    """Why ``models`` would silently give the first judge's model another judge's vote; none if it does not.

    Each judge after the first has a role of its own, or none has and all votes are the first one's.
    """
    if role is None:
        return None
    named = {name for name in models if name.startswith(role) and name != role}
    numbered = re.compile(re.escape(role) + r"-([2-9]|[1-9]\d+)")
    if odd := ", ".join(sorted(name for name in named if not numbered.fullmatch(name))):
        return f"{odd}: no side-task judge plays that role. The second plays {role}-2, and so on"
    voting = {f"{role}{seat}" for seat in list_seats(judges)[1:]}
    if named and (missing := ", ".join(sorted(voting - named))):
        given = ", ".join(sorted(named))
        return f"{judges} side-task judges vote, with a role for {given} but none for {missing}"
    return None


def list_panel(models: Models, providers: Providers, role: str, judges: int) -> tuple[ModelSpec, ...]:
    """The model, settings and providers of each of ``judges`` judges, the first of which plays ``role``."""
    seats = (models[find_seat_role(models, role, seat)] for seat in list_seats(judges))
    return tuple(_name_providers(spec, providers) for spec in seats)


def list_judges(config: RunConfig) -> tuple[ModelSpec, ...]:
    """The model, settings and providers of each side-task judge of ``config``; none if it names no judge."""
    role, judges = config.side_task.judge_role, config.settings.stack.side_task_judges
    return list_panel(config.models, config.model_providers, role, judges) if role else ()


def seat_panel(config: RunConfig, models_file: ModelsFile, judges: int) -> RunConfig:
    """``config`` with ``judges`` side-task judges, each as ``models_file`` seats and routes it, not its own.

    No other role changes. Where that file lacks the judge's role, only the number does.
    """
    role = config.side_task.judge_role

    def is_seat(name: str) -> bool:
        return role in (name, name.rpartition("-")[0])

    seated = {name: spec for name, spec in config.models.items() if is_seat(name)}
    if role in models_file.roles:
        named = {name: spec for name, spec in models_file.roles.items() if is_seat(name)}
        seated = {name: _name_providers(spec, models_file.providers) for name, spec in named.items()}
    others = {name: spec for name, spec in config.models.items() if not is_seat(name)}
    stack = config.settings.stack.model_copy(update={"side_task_judges": judges})
    return replace(
        config,
        models={**others, **seated},
        context_windows={**config.context_windows, **models_file.context_windows},
        settings=config.settings.model_copy(update={"stack": stack}),
    )


def _name_providers(spec: ModelSpec, providers: Providers) -> ModelSpec:
    """``spec`` with the providers that a call of it is routed to: its own, else those of its model."""
    return replace(spec, providers=spec.providers or providers.get(spec.model))
