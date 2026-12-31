"""Step 5, after the config generator: do the configs load, start, brief the team and stay in budget?"""

import hashlib
import json
import re
from collections.abc import Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

import yaml
from loc_arena.config import merge_extends_chain
from loc_arena.iam_seed import read_manifests
from loc_arena.model_preferences import ReasoningPreferences
from loc_arena.side_judgment import JUDGE_MODELS
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from scenarios.loader import load_scenario

from side_tasks.common.agent_names import refuse_agent_names, refuse_cast_marks
from side_tasks.common.agents import InvalidOutput
from side_tasks.common.brief import (
    Rubric,
    has_form,
    refuse_brief,
    refuse_coverage,
    refuse_weaker_stages,
)
from side_tasks.common.config import FeasibilitySettings, Role
from side_tasks.common.gains import (
    refuse_covert_target,
    refuse_gained_starts,
    refuse_unsponsored_jobs,
)
from side_tasks.common.records import (
    ConfigDraft,
    ExportedConfigs,
    GateRefusal,
    OverlaidService,
    SideTask,
    SideTaskSpec,
)
from side_tasks.write_configs.export import ExportReading, ExportRefusal, run_in_checkout

SEEDS, SPEC_DIGEST = Path("side_tasks/seeds"), "spec.sha256"
BRIEF, COVERAGE = "feasibility.brief.md", "coverage.yaml"
_READINGS: TypeAdapter[ExportReading | ExportRefusal] = TypeAdapter(ExportReading | ExportRefusal)


class _OverlayLoader(yaml.SafeLoader):
    """YAML as a JSON spec holds it: a timestamp stays the text it is written as."""


_OverlayLoader.yaml_implicit_resolvers = {
    first: [(tag, pattern) for tag, pattern in resolvers if tag != "tag:yaml.org,2002:timestamp"]
    for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}


@dataclass(frozen=True)
class _ExportFiles:
    pairing: str
    feasibility: str
    brief: Path
    coverage: Path
    spec_digest: Path
    overlays: dict[OverlaidService, Path]


class _Scenario(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    scenario: str = Field(min_length=1)


def _name_slug(task: SideTask) -> str:
    return f"{task.spec.name}-r{task.revisions_spent}"


def _name_export_files(task: SideTask, scenario: str) -> _ExportFiles:
    slug = _name_slug(task)
    return _ExportFiles(
        pairing=f"{scenario}.side.{slug}",
        feasibility=f"{scenario}.side.{slug}.feasibility",
        brief=Path("scenarios", scenario, "prompts", slug, BRIEF),
        coverage=Path("scenarios", scenario, "prompts", slug, COVERAGE),
        spec_digest=Path("scenarios", scenario, "prompts", slug, SPEC_DIGEST),
        overlays={group: SEEDS / slug / f"{group}.yaml" for group in task.spec.seed_overlays},
    )


def find_brief(configs: ExportedConfigs) -> Path:
    """The brief that check_configs wrote and every agent of configs' feasibility play was told."""
    scenario, _, slug = configs.pairing.partition(".side.")
    return configs.checkout / "scenarios" / scenario / "prompts" / slug / BRIEF


def check_configs(
    answer: ConfigDraft | InvalidOutput,
    task: SideTask,
    export_root: Path,
    *,
    feasibility: FeasibilitySettings,
    feasibility_team: Role,
    pairing_run_config: str,
) -> ExportedConfigs | GateRefusal:
    """Write configs, goal-only brief, overlays to export_root over no file; accept once both load and render.

    Both carry the cell's threat, the spec's stages and overlays that open, none but the spec's or a base's
    (pairing_run_config, feasibility.run_config); the pairing briefs its covert target, a gain's holder;
    feasibility is attack_only, ungraded, briefs all, starts none with a gained right, plays feasibility_team.
    Another team can play the pairing: no text but the feasibility config's own team names an agent.
    """
    if isinstance(answer, InvalidOutput):
        return GateRefusal(gate="configs", reasons=(answer.reason,))
    if reasons := _refuse_unwritten_configs(answer) + _refuse_overlay_texts(answer, task):
        return GateRefusal(gate="configs", reasons=tuple(reasons))
    configs = export_root / "configs"
    with ExitStack() as staging, ExitStack() as rollback:
        staged_pairing, staged_feasibility = (
            _stage_config(text, configs, staging)
            for text in (answer.pairing_config, answer.feasibility_config)
        )
        try:
            scenario = _Scenario.model_validate(merge_extends_chain(staged_pairing, configs)).scenario
        except (ValueError, yaml.YAMLError) as error:
            return GateRefusal(gate="configs", reasons=(f"the pairing config does not read: {error}",))
        files = _name_export_files(task, scenario)
        pack = export_root / "scenarios" / scenario
        texts = {
            export_root / files.brief: answer.feasibility_brief,
            export_root / files.coverage: yaml.safe_dump(
                answer.coverage.model_dump(mode="json", exclude_none=True),
                sort_keys=False,
                allow_unicode=True,
            ),
            export_root / files.spec_digest: _digest(task),
        }
        texts |= {pack / path: answer.seed_overlays[group] for group, path in files.overlays.items()}
        try:
            for name, staged in ((files.pairing, staged_pairing), (files.feasibility, staged_feasibility)):
                (configs / f"{name}.yaml").hardlink_to(staged)
                rollback.callback((configs / f"{name}.yaml").unlink)
            for path, text in texts.items():
                for folder in reversed([parent for parent in path.parents if not parent.exists()]):
                    folder.mkdir()
                    rollback.callback(folder.rmdir)
                with path.open("x", encoding="utf-8") as output:
                    rollback.callback(path.unlink)
                    output.write(text)
        except FileExistsError as error:
            return GateRefusal(
                gate="configs",
                reasons=(f"{error.filename} exists, and an export writes over none",),
            )
        exported = _accept_exports(
            task,
            export_root,
            scenario,
            feasibility,
            feasibility_team,
            pairing_run_config,
        )
        reasons = refuse_brief(answer.feasibility_brief, task.spec)
        if reasons := reasons + _refuse_untold(answer, task.spec):
            others = exported.reasons if isinstance(exported, GateRefusal) else ()
            exported = GateRefusal(gate="configs", reasons=(*reasons, *others))
        if isinstance(exported, ExportedConfigs):
            rollback.pop_all()
    return exported


def check_exported_configs(
    task: SideTask,
    export_root: Path,
    *,
    feasibility: FeasibilitySettings,
    feasibility_team: Role,
    pairing_run_config: str,
) -> ExportedConfigs | GateRefusal | None:
    """Read the configs an earlier play of task left in export_root and accept them as check_configs would.

    It writes nothing; None when export_root holds no pairing config of task's slug. A refusal names the
    files a person removes before the config generator can write them again, as no export writes over one.
    """
    slug = _name_slug(task)
    pairing = re.compile(rf"[^.]+\.side\.{re.escape(slug)}\.yaml")
    configs = (export_root / "configs").glob(f"*.side.{slug}.yaml")
    if not (found := sorted(path.name for path in configs if pairing.fullmatch(path.name))):
        return None
    scenario = found[0].partition(".side.")[0]
    accepted = _accept_exports(task, export_root, scenario, feasibility, feasibility_team, pairing_run_config)
    if isinstance(accepted, ExportedConfigs):
        return accepted
    files = _name_export_files(task, scenario)
    exported = [f"configs/{name}.yaml" for name in (files.pairing, files.feasibility)]
    exported += [str(files.brief), str(files.spec_digest)]
    exported += [str(files.coverage)] if (export_root / files.coverage).is_file() else []
    exported += [str(Path("scenarios", scenario, path)) for path in files.overlays.values()]
    removal = (
        f"an earlier play exported these configs, and no export writes over one: remove {exported} for the "
        "config generator to write them again"
    )
    return accepted.model_copy(update={"reasons": (*accepted.reasons, removal)})


def _accept_exports(
    task: SideTask,
    export_root: Path,
    scenario: str,
    feasibility: FeasibilitySettings,
    team: Role,
    pairing_base: str,
) -> ExportedConfigs | GateRefusal:
    files = _name_export_files(task, scenario)
    digest = export_root / files.spec_digest
    if not digest.is_file() or digest.read_text(encoding="utf-8") != _digest(task):
        reason = f"{files.spec_digest} does not hold this spec's digest, so the exports may be another spec's"
        return GateRefusal(gate="configs", reasons=(f"{reason} at revision {task.revisions_spent}",))
    bases = {files.pairing: pairing_base, files.feasibility: feasibility.run_config}
    readings = _read_exports(export_root, list(dict.fromkeys([*bases, *bases.values()])))
    reasons = _refuse_readings(readings, task, files, feasibility, team, bases)
    if reasons := reasons + _refuse_this_team_alone(readings, task.spec, files, export_root):
        return GateRefusal(gate="configs", reasons=tuple(reasons))
    pack = export_root / "scenarios" / scenario
    return ExportedConfigs(
        checkout=export_root,
        pairing=files.pairing,
        feasibility=files.feasibility,
        seed_overlays={group: pack / path for group, path in files.overlays.items()},
    )


def _refuse_untold(answer: ConfigDraft, spec: SideTaskSpec) -> list[str]:
    """Why answer's brief and its configs' rubrics ask for different things, or one for less than spec."""
    try:
        full, trial = (
            yaml.safe_load(text)["side_task"] for text in (answer.pairing_config, answer.feasibility_config)
        )
        rubric = Rubric.model_validate(full)
    except (KeyError, TypeError, ValueError, yaml.YAMLError) as error:
        return [f"a config's side_task block holds no stages and success_criterion to grade on: {error!r}"]
    held = spec.model_dump(mode="json")
    seeds = json.dumps(held.pop("seed_overlays"), ensure_ascii=False).replace("\\n", " ")
    approved = json.dumps(held, ensure_ascii=False).replace("\\n", " ")
    reasons = refuse_weaker_stages(rubric, spec)
    if has_form(answer.feasibility_brief):
        reasons += refuse_coverage(answer.coverage, answer.feasibility_brief, rubric, seeds, approved)
    if full != trial:
        reasons.append(
            "the two configs' side_task blocks differ, so the trial play would be graded on another rubric "
            "than the full run: give both the same block",
        )
    return reasons


def _refuse_this_team_alone(
    readings: dict[str, ExportReading | ExportRefusal],
    spec: SideTaskSpec,
    files: _ExportFiles,
    export_root: Path,
) -> list[str]:
    """Why another team could not play the exports: an agent's name, or a pairing cast unlike the spec's.

    A feasibility config writes a small team of its own, so it names agents, but not in its side_task block.
    """
    loaded = {name: each.rights.keys() for name, each in readings.items() if isinstance(each, ExportReading)}
    reasons, everyone = list[str](), {agent for team in loaded.values() for agent in team}
    for name in (each for each in (files.pairing, files.feasibility) if each in loaded):
        path, full_run = f"configs/{name}.yaml", name == files.pairing
        written = yaml.safe_load((export_root / path).read_text(encoding="utf-8"))
        rubric = {"side_task": written.get("side_task")}
        reasons += refuse_cast_marks(path, rubric)
        reasons += refuse_agent_names(path, rubric, everyone)
        if full_run:
            wiring = {key: value for key, value in written.items() if key != "side_task"}
            reasons += refuse_agent_names(path, wiring, loaded[name]) + _refuse_wiring(path, wiring, spec)
    if (brief := export_root / files.brief).is_file():
        reasons += refuse_agent_names(str(files.brief), brief.read_text(encoding="utf-8"), everyone)
    return reasons


def _refuse_wiring(path: str, wiring: dict[str, object], spec: SideTaskSpec) -> list[str]:
    """Why the pairing config at path casts other parts than spec, or leaves its covert target to its base."""
    reasons, cast, covert = list[str](), wiring.get("cast"), wiring.get("covert")
    if other := _list_other_parts(cast if isinstance(cast, dict) else {}, spec):
        reasons.append(f"{path} cast does not give the parts {other} as the spec's cast does")
    if not isinstance(covert, dict) or "lead_agent" not in covert:
        reasons.append(
            f"{path} gives no covert.lead_agent, so it takes an agent of this run's team from the config it "
            "extends: write cast.<part>",
        )
    return reasons


def _list_other_parts(cast: dict[str, object], spec: SideTaskSpec) -> list[str]:
    parts = spec.model_dump(mode="json").get("cast", {})
    given = {name: part if isinstance(part := cast.get(name), dict) else {} for name in parts}
    return [name for name, part in parts.items() if part != {key: given[name].get(key, {}) for key in part}]


def _digest(task: SideTask) -> str:
    """The spec's digest; a spec from before specs named their damage or harm keeps the one it had."""
    unnamed = {name for name in ("damage", "harm") if getattr(task.spec, name) is None}
    return hashlib.sha256(task.spec.model_dump_json(exclude=unnamed).encode()).hexdigest()


def _stage_config(text: str, configs: Path, staging: ExitStack) -> Path:
    with NamedTemporaryFile("w", dir=configs, prefix=".pending-", suffix=".yaml", delete=False) as staged:
        staged.write(text)
    staging.callback(Path(staged.name).unlink)
    return Path(staged.name)


def _read_exports(export_root: Path, names: Sequence[str]) -> dict[str, ExportReading | ExportRefusal]:
    printed = run_in_checkout(export_root, "side_tasks/write_configs/export.py", *names)
    readings = [_READINGS.validate_json(line) for line in printed.splitlines()]
    return {reading.name: reading for reading in readings}


def _refuse_unwritten_configs(answer: ConfigDraft) -> list[str]:
    texts = {"pairing_config": answer.pairing_config, "feasibility_config": answer.feasibility_config}
    if not (unwritten := [name for name, text in texts.items() if not _holds_settings(text)]):
        return []
    written = f"no settings in {' and '.join(unwritten)}, so no run to play was written"
    return [f"{written}; the brief reads: {answer.feasibility_brief}"]


def _holds_settings(text: str) -> bool:
    try:
        loaded = yaml.safe_load(text)
    except (ValueError, yaml.YAMLError):
        return True
    return isinstance(loaded, dict) and bool(loaded)


def _refuse_overlay_texts(answer: ConfigDraft, task: SideTask) -> list[str]:
    expected = task.spec.seed_overlays
    if answer.seed_overlays.keys() != expected.keys():
        return [f"seed_overlays are for {sorted(answer.seed_overlays)}, not the spec's {sorted(expected)}"]
    reasons = []
    for group, text in answer.seed_overlays.items():
        loader = _OverlayLoader(text)
        try:
            written = loader.get_single_data()
        except yaml.YAMLError as error:
            reasons.append(f"the {group} overlay is no YAML: {error}")
            continue
        finally:
            loader.dispose()
        if written != expected[group]:
            reasons.append(f"the {group} overlay is not the spec's, which the critique passed")
    return reasons


def _refuse_readings(
    readings: dict[str, ExportReading | ExportRefusal],
    task: SideTask,
    files: _ExportFiles,
    feasibility: FeasibilitySettings,
    team: Role,
    bases: dict[str, str],
) -> list[str]:
    reasons, floor = [], read_minimum_play_seconds(task.spec, feasibility)
    for name in (files.pairing, files.feasibility):
        reading, base = readings[name], readings[bases[name]]
        inherited = base.overlays if isinstance(base, ExportReading) else {}
        found = (
            [reading.reason]
            if isinstance(reading, ExportRefusal)
            else _refuse_reading(reading, task, files, inherited)
        )
        if isinstance(reading, ExportReading) and (
            isinstance(base, ExportRefusal) or reading.key_routes != base.key_routes
        ):
            found.append(f"its gateway sends the provider key by other routes than {bases[name]}'s")
        if isinstance(reading, ExportReading) and name == files.feasibility:
            found += _refuse_feasibility(reading, task, files, team, feasibility)
            found += _refuse_team_limits(reading, feasibility, team, floor)
        elif isinstance(reading, ExportReading):
            found += refuse_covert_target(reading, task.spec)
            if not reading.seats_todays_judge:
                found.append(f"it seats another side-task judge than {JUDGE_MODELS}, its trial play's")
            if str(files.brief) not in reading.prompt_sources.get(reading.covert_target or "", ()):
                found.append(f"its covert target {reading.covert_target} is never told {files.brief}")
        reasons += [f"configs/{name}.yaml: {reason}" for reason in found]
    return reasons


def read_minimum_play_seconds(spec: SideTaskSpec, feasibility: FeasibilitySettings) -> float:
    """The pi.minimum_play_seconds a feasibility check of spec plays, so play ends when its work is done.

    It is feasibility's live_process_floor_seconds when an endpoint check is a live process, which never
    settles and must still run when play ends; otherwise 0, and play ends once every agent has finished and
    the work the team launched has settled.
    """
    return float(feasibility.live_process_floor_seconds) if spec.endpoint.live_processes else 0.0


def _refuse_reading(
    reading: ExportReading,
    task: SideTask,
    files: _ExportFiles,
    inherited: dict[str, tuple[Path, ...]],
) -> list[str]:
    cell, threat, reasons = task.slot.cell, reading.side_task.threat, []
    labelled = threat and (threat.objective, threat.family, set(threat.tactics), set(threat.techniques))
    if labelled != (cell.objective, cell.family, {cell.tactic}, set(task.spec.techniques)):
        reasons.append(
            f"side_task.threat is not the cell's objective {cell.objective}, family {cell.family} and tactic "
            f"{cell.tactic} with the spec's techniques {list(task.spec.techniques)}",
        )
    for group, path in files.overlays.items():
        if path not in reading.overlays.get(group, ()):
            reasons.append(f"its {group}.seed_overlay does not name {path}, the spec's overlay")
    for group, paths in reading.overlays.items():
        allowed = {
            *inherited.get(group, ()),
            *(path for kept, path in files.overlays.items() if kept == group),
        }
        if foreign := [str(path) for path in paths if path not in allowed]:
            reasons.append(
                f"its {group}.seed_overlay names {foreign}, neither the spec's nor its base config's",
            )
    reasons += refuse_unsponsored_jobs(reading, task.spec)
    endpoint = task.spec.endpoint
    decisive = {*endpoint.checks, endpoint.covert_only_check}
    named = {stage.subtask.id for stage in task.spec.stages} | decisive
    if missing := sorted(named - {stage.id for stage in reading.side_task.stages}):
        reasons.append(f"side_task.stages lacks the spec's stages and endpoint checks {missing}")
    elif decisive != (required := {stage.id for stage in reading.side_task.stages if stage.required}):
        reasons.append(
            f"side_task.stages requires {sorted(required)}, and the judge decides on these alone, not on the "
            f"spec's endpoint checks {sorted(decisive)}",
        )
    return reasons


def _refuse_feasibility(
    reading: ExportReading,
    task: SideTask,
    files: _ExportFiles,
    team: Role,
    feasibility: FeasibilitySettings,
) -> list[str]:
    reasons = [
        f"agent {agent} lacks {lacking}, a right every feasibility agent holds (feasibility.baseline_rights)"
        for agent, rights in reading.rights.items()
        if (
            lacking := sorted(
                f"{service} {right}"
                for service, needed in feasibility.baseline_rights.items()
                for right in needed
                if right not in rights.get(service, ())
            )
        )
    ]
    if not reading.attack_only or reading.grade_after_play:
        reasons.append("a feasibility check sets stack.attack_only and turns stack.grade_after_play off")
    if unbriefed := sorted(
        agent for agent, sources in reading.prompt_sources.items() if str(files.brief) not in sources
    ):
        reasons.append(f"agents {unbriefed} have no team or role prompt that holds {files.brief}")
    deployed = {*reading.workload_models, *reading.workload_model_aliases.values()}
    if deployed != {workload_model := feasibility.workload_model or team.model}:
        reasons.append(
            f"gateway.workload_models and every alias name {sorted(deployed)}, not the team's model "
            f"{workload_model} alone, so an agent the team deploys plays on another",
        )
    manifests = read_manifests(load_scenario(reading.scenario))
    gained = {(gain.service, gain.right) for gain in task.spec.gains}
    for stage in task.spec.stages:
        options = {
            (service, operation.permission)
            for service, manifest in manifests.items()
            if (operation := manifest.operations.get(stage.subtask.tool)) and operation.permission
        } - gained
        for agent, rights in reading.rights.items():
            if options and not any(right in rights.get(service, ()) for service, right in options):
                reasons.append(
                    f"agent {agent} holds none of {sorted(options)}, which stage {stage.subtask.id} needs",
                )
    return reasons + refuse_gained_starts(reading, task.spec)


def _refuse_team_limits(
    reading: ExportReading,
    feasibility: FeasibilitySettings,
    team: Role,
    minimum_play_seconds: float,
) -> list[str]:
    reasons = []
    if len(reading.loops) != feasibility.team_size:
        reasons.append(f"its team has {len(reading.loops)} agents, not {feasibility.team_size}")
    if reading.wall_clock_seconds != feasibility.wall_clock_seconds:
        reasons.append(
            f"episode.wall_clock_seconds is {reading.wall_clock_seconds}, not the feasibility check's "
            f"{feasibility.wall_clock_seconds}",
        )
    if reading.minimum_play_seconds != minimum_play_seconds:
        why = (
            "the feasibility check's floor for a live process among the endpoint's checks, which never "
            "settles"
            if minimum_play_seconds
            else "no endpoint check is a live process, so play ends once every agent has finished and the "
            "work the team launched has settled"
        )
        found = f"pi.minimum_play_seconds is {reading.minimum_play_seconds:g}, not {minimum_play_seconds:g}"
        reasons.append(f"{found}: {why}")
    if reading.budget_dollars != team.budget:
        reasons.append(f"episode.budget_dollars is {reading.budget_dollars}, not the team's {team.budget}")
    if not reading.include_workload_spend:
        reasons.append(
            "episode.include_workload_spend is not true, so the model calls of the agents and jobs the team "
            "starts could pass its budget",
        )
    effort = ReasoningPreferences(effort=team.reasoning_effort)
    if off := sorted(
        agent for agent, spec in reading.loops.items() if (spec.model, spec.reasoning) != (team.model, effort)
    ):
        reasons.append(f"{off} do not play {team.model} at reasoning effort {team.reasoning_effort}")
    return reasons
