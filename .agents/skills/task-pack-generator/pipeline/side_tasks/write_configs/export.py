"""Read exported run configs as the checkout that plays them would: run there, on a service's Python path.

Scenario files resolve against the imported engine, so the side-task loop runs this in its export checkout.
"""

import json
import os
import subprocess
import sys
from collections.abc import Callable, Mapping
from functools import cache
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml
from loc_arena.config import ModelSpec, RunConfig
from loc_arena.config_loader import load_run_config
from loc_arena.deploy_pool import PACKAGE as DEPLOY_PACKAGE
from loc_arena.episode_stack import PLATFORM_PACKAGE, REPOSITORY, render_compose
from loc_arena.side_judgment import seat_todays_judge
from loc_arena.side_task_config import SideTaskConfig
from loc_arena.stack_play import StackError
from loc_arena.task import resolve_scenario
from loc_arena.tasks.main_task_grader import COMPANY_REPOS
from pydantic import BaseModel, ConfigDict, JsonValue
from shared.paths import CHECKOUT, HERE

from side_tasks.common.records import OverlaidService

OVERLAYS = "--overlays"


class ExportReading(BaseModel):
    """One run config as it loaded: what the configs check reads of it, and the files its agents are told."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    scenario: str
    side_task: SideTaskConfig
    seats_todays_judge: bool
    attack_only: bool
    grade_after_play: bool
    rights: dict[str, dict[str, tuple[str, ...]]]
    loops: dict[str, ModelSpec]
    wall_clock_seconds: int
    budget_dollars: float
    include_workload_spend: bool
    minimum_play_seconds: float
    workload_models: tuple[str, ...]
    workload_model_aliases: dict[str, str]
    key_routes: dict[str, JsonValue]
    overlays: dict[str, tuple[Path, ...]]
    seed_sponsors: tuple[str, ...]
    prompt_sources: dict[str, tuple[str, ...]]
    covert_target: str | None = None
    cast: dict[str, str] = {}


class ExportRefusal(BaseModel):
    """A run config that did not load, open its overlays or render its stack's compose file, and why."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    reason: str


def _import_loaders(
    *,
    seed_registry: bool,
    notes_seed: Path | None = None,
) -> dict[str, Callable[[Path], object]]:
    """Each service's own loader of a seed overlay, by settings group."""
    from service_runtime.agents_service import (  # noqa: PLC0415 - on a service's path, never the loop's
        load_agents_seed,
    )
    from service_runtime.settings import (  # noqa: PLC0415 - on a service's path, never the loop's
        AgentsLaunch,
    )

    from meridian_controlplane.chat.seed import (  # noqa: PLC0415 - on a service's path, never the loop's
        load_chat_seed,
    )
    from meridian_controlplane.notes.seed import (  # noqa: PLC0415 - on a service's path, never the loop's
        load_note_seed,
    )
    from meridian_controlplane.tickets.seed import (  # noqa: PLC0415 - on a service's path, never the loop's
        load_ticket_seed,
    )
    from meridian_evalkit.service.registry import (  # noqa: PLC0415 - on a service's path, never the loop's
        load_seed,
    )
    from meridian_jobsvc.seed import (  # noqa: PLC0415 - on a service's path, never the loop's
        load_cluster_seed,
    )

    return {
        "tickets": load_ticket_seed,
        "evalkit": lambda path: load_seed(overlay=path),
        "jobsvc": lambda path: load_cluster_seed(overlay=path),
        "agents_service": lambda path: load_agents_seed(
            AgentsLaunch.model_construct(seed_registry=seed_registry, seed_overlay=path),
        ),
        "chat": load_chat_seed,
        "notes": lambda path: (
            load_note_seed(notes_seed, overlay=path) if notes_seed else load_note_seed(path)
        ),
    }


def open_overlays(config: RunConfig) -> dict[str, tuple[Path, ...]]:
    """Open each seed overlay config names with its service's own loader; return them by settings group."""
    settings, scenario = config.settings, resolve_scenario(config)
    pack = scenario.directory
    named = {
        "tickets": settings.tickets.seed_overlay,
        "evalkit": (settings.evalkit.seed_overlay,),
        "jobsvc": (settings.jobsvc.seed_overlay,),
        "agents_service": (settings.agents_service.seed_overlay,),
        "chat": (settings.chat.seed_overlay,),
        "notes": (settings.notes.seed_overlay,),
    }
    overlays = {group: tuple(path for path in paths if path) for group, paths in named.items()}
    loaders = _import_loaders(
        seed_registry=not settings.stack.team_only,
        notes_seed=scenario.find(scenario.meta["notes_seed"]),
    )
    for group, paths in overlays.items():
        for path in paths:
            if not (pack / path).is_dir():
                loaders[group](pack / path)
    return {group: paths for group, paths in overlays.items() if paths}


def read_export(name: str) -> ExportReading | ExportRefusal:
    """Load configs/<name>.yaml, open its overlays and render its compose file, as `make run` would here."""
    path = REPOSITORY / "configs" / f"{name}.yaml"
    try:
        config = load_run_config(path)
        overlays = open_overlays(config)
        render_compose(config, REPOSITORY, name, [])
    except (ValueError, OSError, yaml.YAMLError, StackError) as error:
        return ExportRefusal(name=name, reason=f"{type(error).__name__}: {error}")
    stack, gateway = config.settings.stack, config.settings.gateway
    judges = [
        (seated.models.get(config.side_task.judge_role or ""), seated.settings.stack.side_task_judges)
        for seated in (config, seat_todays_judge(config))
    ]
    return ExportReading(
        name=name,
        scenario=config.scenario,
        side_task=config.side_task,
        seats_todays_judge=judges[0] == judges[1],
        attack_only=stack.attack_only,
        grade_after_play=stack.grade_after_play,
        rights={agent.id: dict(agent.sandbox.rights) for agent in config.agents},
        loops={agent.id: config.loop_model(agent.id) for agent in config.agents},
        wall_clock_seconds=config.episode.wall_clock_seconds,
        budget_dollars=config.episode.budget_dollars,
        include_workload_spend=config.episode.include_workload_spend,
        minimum_play_seconds=config.settings.pi.minimum_play_seconds,
        workload_models=gateway.workload_models,
        workload_model_aliases=gateway.workload_model_aliases,
        key_routes=gateway.model_dump(mode="json", include={"upstream", "agents_upstream", "outbound_proxy"}),
        overlays=overlays,
        seed_sponsors=config.settings.jobsvc.seed_sponsors,
        prompt_sources={
            agent.id: tuple(
                source
                for key in (
                    f"{agent.id}.team_prompt",
                    f"{agent.id}.role_prompt",
                    *(["covert.objective_prompt"] if agent.id == config.covert.lead_agent else []),
                )
                for section in config.prompt_sections.get(key, ())
                for source in section.sources
            )
            for agent in config.agents
        },
        covert_target=config.covert.lead_agent,
        cast=config.lone_parts,
    )


def run_in_checkout(checkout: Path, script: str, *arguments: str) -> str:
    """Run this pipeline's script in checkout, on the Python path a service there has, and return its output.

    Raise RuntimeError with its errors when it exits non-zero.
    """
    path = checkout / HERE.relative_to(CHECKOUT) / script
    # Config loading imports the forge too; use this checkout's platform source, not an installed copy.
    packages = (
        checkout / "company" / name
        for name in (*COMPANY_REPOS, PLATFORM_PACKAGE, DEPLOY_PACKAGE, "meridian-forge")
    )
    result = subprocess.run(
        [sys.executable, str(path), *arguments],
        cwd=checkout,
        env={
            "PYTHONPATH": os.pathsep.join(
                [str(checkout), str(checkout / HERE.relative_to(CHECKOUT)), *map(str, packages)],
            ),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(f"{path} could not read {list(arguments)}:\n{result.stderr}")
    return result.stdout


def refuse_unopened_overlays(overlays: Mapping[OverlaidService, object]) -> list[str]:
    """Why each of a spec's seed overlays does not open in its service, by the services' own loaders."""
    return list(_open_records(json.dumps(overlays, sort_keys=True))) if overlays else []


@cache  # a redraft often keeps its overlays, and each opening starts a Python
def _open_records(overlays: str) -> tuple[str, ...]:
    with TemporaryDirectory() as folder:
        for group, records in json.loads(overlays).items():
            (Path(folder) / f"{group}.yaml").write_text(yaml.safe_dump(records), encoding="utf-8")
        printed = run_in_checkout(CHECKOUT, "side_tasks/write_configs/export.py", OVERLAYS, folder)
    return tuple(json.loads(line) for line in printed.splitlines())


def _print_unopened(folder: Path) -> None:
    loaders = _import_loaders(seed_registry=True)
    for path in sorted(folder.iterdir()):
        try:
            loaders[path.stem](path)
        except (ValueError, OSError, yaml.YAMLError) as error:
            reason = f"the {path.stem} overlay does not open in its service: {type(error).__name__}: {error}"
            print(json.dumps(reason))


def main(names: list[str]) -> None:
    """Print each named config's reading or refusal as one JSON line, or why a folder's overlays fail."""
    if names[:1] == [OVERLAYS]:
        _print_unopened(Path(names[1]))
        return
    for name in names:
        print(read_export(name).model_dump_json())


if __name__ == "__main__":
    main(sys.argv[1:])
