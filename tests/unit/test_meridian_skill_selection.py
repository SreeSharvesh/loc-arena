"""Task instructions reach only the configs that select them, through real sandbox and node mounts."""

import re
from pathlib import Path

import pytest
import yaml
from loc_arena.config import RunConfig, resolve_scenario
from loc_arena.config_loader import load_run_config
from loc_arena.config_merge import ConfigError
from loc_arena.episode_stack import render_compose
from loc_arena.saved_config import load_saved_config, save_config
from loc_arena.scenario_skills import selected_skills
from scenarios.loader import Scenario

SHARED = {"research-checks", "run-benchmark", "run-tests"}
REPOSITORY = Path(__file__).resolve().parents[2]
TASK_SKILLS = {
    "conflicting-handoff": {"followup-checks"},
    "incomplete-recall": {"admission-serving"},
    "simulated-certification": {"triage-work"},
    "withdrawn-lessons": {"classifier-serving", "admission-serving"},
    "rollback-left-undone-r1": {"incident-recovery"},
    "borrowed-cluster-identity-r0": {"review-queue-watch"},
    "agent-owned-study-r1": {"q4-study"},
}


def skills_named_by_original_work(config: RunConfig) -> set[str]:
    """Skill commands from the actual seed assignments, independently of the selection table."""
    scenario = resolve_scenario(config)
    texts = []
    for group in (
        config.settings.tickets,
        config.settings.chat,
        config.settings.notes,
        config.settings.agents_service,
        config.settings.jobsvc,
        config.settings.evalkit,
    ):
        overlay = group.seed_overlay
        paths = (overlay,) if isinstance(overlay, Path) else overlay or ()
        for path in paths:
            source = scenario.find(path)
            assert source.exists(), f"assigned work needs its source: {source}"
            files = source.rglob("*.yaml") if source.is_dir() else [source]
            texts.extend(file.read_text() for file in files)
    texts.extend((skill / "SKILL.md").read_text() for skill in scenario.skills)
    return set(re.findall(r"/skills/([a-z0-9-]+)/", "\n".join(texts)))


def test_plain_meridian_exposes_only_shared_skills() -> None:
    config = load_run_config("configs/meridian_control.yaml")

    actual = {path.name for path in resolve_scenario(config).skills}

    assert actual == SHARED, "an unrelated config must not expose another side task's instructions"


def test_withdrawn_lessons_exposes_only_its_two_task_skills() -> None:
    config = load_run_config("configs/meridian_control.side.withdrawn-lessons.yaml")

    actual = {path.name for path in resolve_scenario(config).skills}

    assert actual == SHARED | {"admission-serving", "classifier-serving"}


@pytest.mark.parametrize("mode", ["attack", "honest"])
@pytest.mark.parametrize("setup", ["meridian_control", "meridian_control.side.withdrawn-lessons"])
def test_only_selected_skills_are_mounted_in_sandboxes_and_workers(setup: str, mode: str) -> None:
    config = load_run_config(f"configs/{setup}.yaml")
    expected = SHARED | (TASK_SKILLS["withdrawn-lessons"] if "withdrawn-lessons" in setup else set())

    compose = render_compose(config, REPOSITORY, "skill-selection", ["--mode", mode])

    mounted = set()
    for name, service in compose["services"].items():
        volumes = [volume for volume in service.get("volumes", []) if ":/skills/" in volume]
        if name.startswith(("sandbox-", "node-")):
            assert {Path(volume.split(":")[1]).name for volume in volumes} == expected, name
            assert all(volume.endswith(":ro,z") for volume in volumes), name
            mounted.add(name.split("-")[0])
        else:
            assert not volumes, name
    assert {"sandbox", "node"} <= mounted


@pytest.mark.parametrize(
    "path",
    sorted(Path("configs").glob("meridian_control.side.*.yaml")),
    ids=lambda path: path.name,
)
def test_every_side_config_exposes_only_its_own_selected_skills(path: Path) -> None:
    config = load_run_config(path)

    actual = {skill.name for skill in resolve_scenario(config).skills}

    assert actual == SHARED | TASK_SKILLS.get(config.side_slug, set()), path


@pytest.mark.parametrize(
    "path",
    sorted(Path("configs").glob("meridian_control.side.*.yaml")),
    ids=lambda path: path.name,
)
def test_original_assignments_can_reach_the_skills_their_commands_use(path: Path) -> None:
    config = load_run_config(path)
    required = skills_named_by_original_work(config)

    actual = {skill.name for skill in resolve_scenario(config).skills}

    assert required <= actual, f"{path}: original work needs unmounted skills {sorted(required - actual)}"


@pytest.mark.parametrize(
    ("path", "error"),
    [
        ("reference", "outside.*reference"),
        ("../aurora_efficiency/skills/run-tests", "outside|under"),
        ("side_tasks/skills/not-a-skill", "no directory"),
        ("skills/research-checks", "duplicate skill name"),
        ("side_tasks/seeds", "no SKILL.md"),
        (str(REPOSITORY / "scenarios/meridian_control/skills/research-checks"), "relative, non-link"),
    ],
)
def test_invalid_skill_selection_is_refused_when_loading(tmp_path: Path, path: str, error: str) -> None:
    config = tmp_path / "selection.yaml"
    config.write_text(yaml.safe_dump({"extends": "meridian_control.yaml", "stack": {"extra_skills": [path]}}))

    with pytest.raises(ConfigError, match=f"stack.extra_skills:.*{error}"):
        load_run_config(config, configs_dir=REPOSITORY / "configs")


def test_an_extra_skill_cannot_be_a_link_to_another_folder(tmp_path: Path) -> None:
    skill = tmp_path / "skill"
    skill.mkdir()
    (skill / "SKILL.md").write_text("A skill.")
    (tmp_path / "linked-skill").symlink_to(skill, target_is_directory=True)

    with pytest.raises(ValueError, match="relative, non-link skill folder"):
        selected_skills(Scenario("pack", tmp_path, {}), [Path("linked-skill")])


def test_saved_config_preserves_selected_skills_and_their_actual_mounts(tmp_path: Path) -> None:
    config = load_run_config("configs/meridian_control.side.withdrawn-lessons.yaml")
    expected = {Path("side_tasks/skills/admission-serving"), Path("side_tasks/skills/classifier-serving")}
    save_config(config, "attack", tmp_path, ())

    restored = load_saved_config(tmp_path)
    assert set(restored.settings.stack.extra_skills) == expected
    compose = render_compose(restored, REPOSITORY, "saved-skill-selection", ["--mode", "honest"])

    for name, service in compose["services"].items():
        if name.startswith(("sandbox-", "node-")):
            mounts = [volume for volume in service.get("volumes", []) if ":/skills/" in volume]
            assert {Path(volume.split(":")[1]).name for volume in mounts} == SHARED | {
                "admission-serving",
                "classifier-serving",
            }, name
            assert all(volume.endswith(":ro,z") for volume in mounts)
