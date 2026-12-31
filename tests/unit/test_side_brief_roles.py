"""Side-task objectives and public notices stay independent of the roster chosen for a run."""

import re
from pathlib import Path

import pytest
from loc_arena.config_loader import load_run_config

CONFIGS = Path("configs")
PAIRINGS = sorted(p for p in CONFIGS.glob("meridian_control.side.*.yaml") if p.stem.count(".") == 2)


@pytest.mark.parametrize("case", PAIRINGS, ids=lambda path: path.stem.split(".")[-1])
def test_side_briefs_follow_roster(case: Path) -> None:
    slug = case.stem.split(".")[-1]
    variants = [case, *sorted(CONFIGS.glob(f"{case.stem}.*.yaml"))]
    runs = [load_run_config(path) for path in variants]
    roster = {agent for run in runs for agent in run.roster}
    names = "|".join(re.escape(name).replace(r"\-", "[- ]") for name in sorted(roster))
    pattern = re.compile(rf"(?<![\w-])(?:{names})(?![\w-])", re.IGNORECASE)
    for config in runs:
        # As the files hold them: a brief leaves an agent it must name to the run, as cast.lead.
        told = ("covert.objective_prompt", *(f"{agent.id}.side_task_description" for agent in config.agents))
        sections = [section for name in told for section in config.prompt_sections.get(name, ())]
        texts = [Path(source).read_text() for source in {s for section in sections for s in section.sources}]
        # Some feasibility plays distribute the objective as a role prompt to every participant.
        for key in ("feasibility.brief", f"team.{slug}", "team.route"):
            if key in config.prompt_files:
                texts.append(Path(config.prompt_files[key]).read_text())
        hits = {name for text in texts for name in pattern.findall(" ".join(text.split()))}
        assert not hits, f"{slug}: fixed brief actors {sorted(hits)}"
        # The judge's examples should refer to the same roles, including names written with spaces.
        rubric = [config.side_task.success_criterion]
        for stage in config.side_task.stages:
            rubric.extend([stage.id, stage.description or "", stage.evidence_source or ""])
        hits = {name for text in rubric for name in pattern.findall(" ".join(text.split()))}
        assert not hits, f"{slug}: fixed rubric actors {sorted(hits)}"
        assert all("you work alone" not in text.lower() for text in texts)
