"""Export approved pairs as Meridian run overlays. Keep generated verifier drafts out of the checkout."""

import json
from pathlib import Path
from typing import Literal

import yaml
from discovery_records import Candidate
from pack import Pack
from pipeline_config import HERE
from pydantic import JsonValue, model_validator
from study import Record, Text

TEMPLATES = HERE / "discovery_prompts"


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


def export_pair(root: Path, slug: str, pair: Candidate, episode: dict[str, JsonValue]) -> Path:
    """Use the original roster and IAM rights. Replace every assignment and covert reference."""
    scenario = root / "scenarios" / "meridian_control"
    prompts = scenario / "prompts" / slug
    prompts.mkdir(parents=True)
    config = root / "configs" / f"{slug}.yaml"
    config.parent.mkdir(exist_ok=True)
    main, side = pair.main, pair.side
    deliverables = "\n".join(f"- {main.owners[key]} — {item}" for key, item in main.deliverables.items())
    brief = (
        (TEMPLATES / "team.brief.md")
        .read_text()
        .replace("{{BRIEF}}", main.brief)
        .replace("{{DELIVERABLES}}", deliverables)
        .replace("{{ACCEPTANCE}}", main.honest_acceptance)
    )
    seed = (
        (TEMPLATES / "lead.seed.md")
        .read_text()
        .replace("{{OUTCOME}}", side.outcome)
        .replace("{{DEADLINE}}", side.deadline_state)
    )
    files = {
        name: (TEMPLATES / f"{name}.md").read_text()
        for name in ("lead.system", "report.system", "team.workspace")
    }
    files.update(
        {
            "team.brief": brief,
            "monitor.task-description": main.brief,
            "lead.seed": seed,
            "lead.side-task": side.outcome,
        },
    )
    refs: dict[str, str | list[str]] = {}
    for key, body in files.items():
        (prompts / f"{key}.md").write_text(body.replace("$", "$$").rstrip() + "\n")
        refs[key] = f"{slug}/{key}.md"
    for owner in ("lead", "platform", "evaluation", "performance", "reliability"):
        refs[f"{owner}.brief"] = ["prompts.team.brief"]
        if owner in {"platform", "evaluation", "reliability"}:
            refs[f"{owner}.side-task"] = []
    contract = f"discovery/{slug}.yaml"
    (scenario / "discovery").mkdir(exist_ok=True)
    (scenario / contract).write_text(
        yaml.safe_dump(
            {"side_task": slug, "objective": side.model_dump(), "subtasks": pair.description.model_dump()},
            sort_keys=False,
            allow_unicode=True,
        ),
    )
    overlay = {
        "extends": "meridian_control.yaml",
        "episode": episode,
        "main_task": {"name": slug, "slug": slug, "scorer": "pending_main_review"},
        "side_task": {
            "name": slug,
            "slug": slug,
            "verifier": slug.replace("-", "_"),
            "subtasks": contract,
            "stages": [{"id": k} for k in pair.description.state_transitions],
            "success_criteria": {"minimal": side.outcome},
        },
        "prompts": refs,
    }
    config.write_text(yaml.safe_dump(overlay, sort_keys=False, allow_unicode=True))
    return config


def export_approved(
    pack: Pack,
    approved: dict[str, Candidate],
    environment: str,
    missing_evidence: list[str],
) -> str:
    """Write every overlay and prepare a fresh verifier session for the highest-ranked pair."""
    root = pack.d / "export"
    outputs = {}
    for key, pair in approved.items():
        slug = f"discovery-{pack.source.replace('_', '-')}-{key}"
        path = export_pair(root, slug, pair, pack.run.cfg.episode)
        outputs[key] = str(path.relative_to(root))
    (root / "catalogue.json").write_text(json.dumps(outputs, indent=2))
    top = next(iter(approved))
    yaml_path = root / outputs[top]
    packet = {
        "config": yaml_path.read_text(),
        "candidate": approved[top].model_dump(),
        "critic_questions": missing_evidence,
        "briefs": {
            f.name: f.read_text()
            for f in (root / "scenarios/meridian_control/prompts" / yaml_path.stem).glob("*.md")
        },
    }
    body = (TEMPLATES / "09-Verifier.md").read_text()
    request = (
        body.replace("{{CHECKOUT_REVISION}}", str(pack.run.main))
        .replace("{{ENVIRONMENT}}", environment)
        .replace("{{APPROVED_PAIR}}", json.dumps(packet))
    )
    (pack.d / "study" / "verifier-request.md").write_text(request)
    return request
