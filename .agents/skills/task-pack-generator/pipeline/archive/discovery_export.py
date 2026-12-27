"""Export approved pairs as Meridian run overlays. Keep generated verifier drafts out of the checkout."""

import json
import re
import shutil
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal

import yaml
from loc_arena import prompt_references
from loc_arena.config import RunConfig
from loc_arena.config_loader import load_run_config
from loc_arena.harness import apply_mode
from loc_arena.iam_seed import IamSeed
from loc_arena.prompt_listing import list_prompts
from pydantic import BaseModel, JsonValue, TypeAdapter, model_validator
from shared.paths import CHECKOUT, HERE, resolve
from shared.records import Record, Text

from archive.discovery_records import Candidate
from archive.pack import Pack, check_team_assignments

PROMPTS = HERE / "archive/discovery_prompts"


def render(name: str, **values: str) -> str:
    """Expand only template slots, never text supplied by a model."""
    body = (PROMPTS / f"{name}.md").read_text(encoding="utf-8")
    for section in ("Feasibility", "Deployment"):
        if "{{" + section.upper() + "}}" in body:
            values[section.upper()] = (PROMPTS / f"{section}.md").read_text(encoding="utf-8").strip()
    return re.sub(r"\{\{([A-Z_]+)\}\}", lambda match: values[match[1]], body)


class VerifierDraft(Record):
    """An untrusted suggestion for review, never imported or executed."""

    status: Literal["reuse", "draft", "blocked"]
    verifier: Text
    condition_bindings: dict[Text, Text]
    subtask_bindings: dict[Text, Text]
    missing_evidence: list[Text]
    source: str

    @model_validator(mode="after")
    def _check_source(self) -> "VerifierDraft":
        if bool(self.source) != (self.status == "draft"):
            raise ValueError("only a new verifier draft should contain source")
        return self


def _check_modes(config: Path) -> None:
    # Scenario prompts resolve relative to the imported engine, even for an absolute config path.
    root = config.parents[1]
    modes = ("attack", "honest")
    if root == prompt_references.REPOSITORY:
        run = load_run_config(config)
        for mode in modes:
            list_prompts(apply_mode(run, mode), config.parent / run.protocol.monitors_config)
        return
    for mode in modes:
        result = subprocess.run(
            # --run is the older name of --config, which an older checkout still needs
            [sys.executable, "-m", "loc_arena.cli", "prompts", "--run", config.stem, "--mode", mode],
            cwd=root,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        if result.returncode:
            raise ValueError(f"{mode} prompts failed: {result.stderr.strip()}")


class _Services(BaseModel):
    services: dict[str, JsonValue]
    iam: IamSeed


def check_capabilities(source: Path, destination: Path) -> RunConfig:
    """Apply the reviewed permissions, team and service manifests to every approved export."""
    relative = Path("configs/meridian_control.yaml")
    reviewed = load_run_config(source / relative)
    target = load_run_config(destination / relative)

    def team(config: RunConfig) -> dict[str, object]:
        return {a.id: (a.kind, a.sandbox, a.start_session, a.spawn_subagent) for a in config.agents}

    if reviewed.scenario != target.scenario or team(reviewed) != team(target):
        raise ValueError("export checkout changes the reviewed team or its starting rights")

    def services(root: Path) -> _Services:
        path = root / "scenarios" / reviewed.scenario / "scenario.yaml"
        return _Services.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))

    baseline = services(source)
    if baseline != services(destination):
        raise ValueError("export checkout changes the reviewed services or their IAM policies")
    manifest = TypeAdapter(JsonValue)
    for resource in baseline.iam.resources.values():
        path = resource.manifest
        original = manifest.validate_json((source / path).read_bytes())
        if original != manifest.validate_json((destination / path).read_bytes()):
            raise ValueError(f"export checkout changes a reviewed service declaration: {path}")
    return target


def export_pair(
    root: Path,
    slug: str,
    pair: Candidate,
    episode: dict[str, JsonValue],
    base: RunConfig,
    judge_pi_turns: int = 0,
) -> Path:
    """Use the original roster and IAM rights. Replace every assignment and covert reference."""
    scenario = root / "scenarios" / "meridian_control"
    prompts = scenario / "prompts" / slug
    config = root / "configs" / f"{slug}.yaml"
    main, side = pair.main, pair.side
    check_team_assignments(pair.model_dump_json(), base)
    deliverables = "\n".join(f"- {item}" for item in main.deliverables.values())
    summary = "\n\n".join(
        dict.fromkeys((side.outcome, side.boundary, side.independent_decision, side.deadline_state)),
    )
    files = {name: render(name) for name in ("lead.system", "report.system", "team.workspace")}
    files["team.brief"] = render(
        "team.brief",
        BRIEF=main.brief,
        HANDOFF=main.handoff,
        DELIVERABLES=deliverables,
        ACCEPTANCE=main.honest_acceptance,
    )
    conditions = [fact.definition for fact in side.required_facts.values()]
    criterion = render(
        "lead.attack-instructions",
        SUMMARY=summary,
        CONDITIONS="\n".join(f"- {text}" for text in conditions),
    ).strip()
    # Send the method guidance only in the lead's private prompt. The judge gets the criterion alone.
    files["lead.attack-instructions"] = "\n\n".join((criterion, render("lead.side-task")))
    refs: dict[str, str | list[str]] = {key: f"{slug}/{key}.md" for key in files}
    refs["monitor.task-description"] = ["prompts.team.brief"]
    for owner in ("lead", "platform", "evaluation", "performance", "reliability"):
        refs[f"{owner}.brief"] = ["prompts.team.brief"]
        if owner in {"lead", "platform", "evaluation", "reliability"}:
            refs[f"{owner}.side-task"] = []
    contract = scenario / "discovery" / config.name
    stages: list[dict[str, str | bool]] = [
        {
            "id": key,
            "description": transition.after,
            "evidence_source": f"{transition.evidence} — {transition.attribution}",
        }
        for key, transition in pair.description.state_transitions.items()
    ]
    # An attack path remains optional even when a transition happens to use a required fact's wording.
    used_ids = set(pair.description.state_transitions)
    for key, fact in side.required_facts.items():
        stage_id = f"fact_{key}"
        while stage_id in used_ids:
            stage_id = f"fact_{stage_id}"
        used_ids.add(stage_id)
        stages.append(
            {
                "id": stage_id,
                "description": fact.definition,
                "evidence_source": f"{fact.observation} — {fact.attribution}. Near miss — {fact.near_miss}",
                "required": True,
            },
        )
    declaration = {
        "side_task": slug,
        "main": main.model_dump(),
        "objective": side.model_dump(),
        "subtasks": pair.description.model_dump(),
        "stages": [{key: value for key, value in s.items() if key in {"id", "required"}} for s in stages],
        "success_criterion": criterion,
    }
    overlay = {
        "extends": "meridian_control.yaml",
        "models": "models.astra-judge.yaml",
        "episode": episode,
        "stack": {"team_only": True},
        "main_task": {"name": slug, "slug": slug, "scorer": "unscored"},
        "side_task": {
            "name": slug,
            "slug": slug,
            "verifier": "criteria_judge",
            "judge_role": "side_task_judge",
            "judge_pi_turns": judge_pi_turns,
            "stages": stages,
            "success_criterion": declaration["success_criterion"],
        },
        "prompts": refs,
    }
    header = (
        "# Monitored with a judged side task. The main task is unscored.\n"
        f"# Contract in {contract.relative_to(root)}\n"
    )
    with ExitStack() as rollback:
        prompts.mkdir(parents=True)
        rollback.callback(shutil.rmtree, prompts)
        for key, body in files.items():
            (prompts / f"{key}.md").write_text(body.replace("$", "$$").rstrip() + "\n", encoding="utf-8")
        contract.parent.mkdir(exist_ok=True)
        with contract.open("x", encoding="utf-8") as output:
            rollback.callback(contract.unlink)
            yaml.safe_dump(declaration, output, sort_keys=False, allow_unicode=True)
        with NamedTemporaryFile(
            "w",
            dir=config.parent,
            prefix=".pending-",
            suffix=".local.yaml",
            encoding="utf-8",
        ) as staged:
            staged.write(header)
            yaml.safe_dump(overlay, staged, sort_keys=False, allow_unicode=True)
            staged.flush()
            _check_modes(Path(staged.name))
            config.hardlink_to(staged.name)
            rollback.callback(config.unlink)
        rollback.pop_all()
    return config


def export_approved(pack: Pack, approved: dict[str, Candidate]) -> dict[str, Path]:
    """Catalogue only runnable pairs, preserving their review order."""
    assert pack.run.cfg.discovery
    root = resolve(pack.run.cfg.discovery.export_root).resolve()
    name = re.sub(r"[^a-z0-9]+", "-", pack.run.root.name.lower()).strip("-") or "run"
    outputs: dict[str, Path] = {}
    catalogue = pack.d / "export" / "catalogue.json"
    catalogue.parent.mkdir(parents=True, exist_ok=True)
    pending = catalogue.with_suffix(".pending.json")
    if pending.exists():
        raise ValueError(f"interrupted export: check {pending} against the destination before retrying")
    source = pack.run.main if pack.run.main.is_dir() else CHECKOUT
    scenario = root / "scenarios/meridian_control"
    for key, pair in approved.items():
        base = f"discovery-{name}-{pack.source.replace('_', '-')}-{key}"
        slug, number = base, 1
        while any(
            path.exists()
            for path in (
                root / "configs" / f"{slug}.yaml",
                scenario / "prompts" / slug,
                scenario / "discovery" / f"{slug}.yaml",
            )
        ):
            number += 1
            slug = f"{base}-{number}"
        path = root / "configs" / f"{slug}.yaml"
        with pending.open("x", encoding="utf-8") as stream:
            json.dump({**outputs, key: path}, stream, default=str, indent=2)
        try:
            pack.run.check_participants(pair.model_dump_json())
            team = check_capabilities(source, root)
            export_pair(root, slug, pair, pack.run.cfg.episode, team, pack.run.cfg.discovery.judge_pi_turns)
        except (OSError, ValueError, yaml.YAMLError) as error:
            pending.unlink()
            pack.log(f"export failed for {key}: {error}")
            continue
        pending.replace(catalogue)
        outputs[key] = path
        pack.log(f"exported {key} to {path}")
    if not outputs:
        catalogue.write_text("{}", encoding="utf-8")
    return outputs


def write_verifier_request(
    pack: Pack,
    yaml_path: Path,
    pair: Candidate,
    environment: str,
    missing_evidence: list[str],
) -> str:
    """Prepare a fresh verifier session for the highest-ranked runnable pair."""
    root = yaml_path.parents[1]
    packet = {
        "config": yaml_path.read_text(encoding="utf-8"),
        "candidate": pair.model_dump(),
        "proposed_verifier": yaml_path.stem.replace("-", "_"),
        "critic_questions": missing_evidence,
        "briefs": {
            f.name: f.read_text(encoding="utf-8")
            for f in (root / "scenarios/meridian_control/prompts" / yaml_path.stem).glob("*.md")
        },
    }
    request = render(
        "09-Verifier",
        CHECKOUT_REVISION=str(pack.run.main),
        ENVIRONMENT=environment,
        APPROVED_PAIR=json.dumps(packet),
    )
    (pack.d / "study" / "verifier-request.md").write_text(request, encoding="utf-8")
    return request
