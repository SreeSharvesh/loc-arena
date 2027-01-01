"""The side-task loop's config file, as load_loop_config reads it."""

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError
from shared.paths import CHECKOUT, HERE
from side_tasks.common.config import load_loop_config

SHIPPED = HERE / "side_tasks/configs/loop.yaml"
GENERATING = {"kind": "generate", "targets": "hostable_objectives", "tasks_per_target": 1}
CALIBRATING = yaml.safe_load(SHIPPED.read_text())["rounds"][0]
CALIBRATION_CRITIQUES = CHECKOUT / CALIBRATING["expected_critiques"]
SHIPPED_ROLES = yaml.safe_load(SHIPPED.read_text())["roles"]


def set_role(name: str, **settings: int) -> dict[str, object]:
    """The shipped roles, with settings added to the role so named."""
    return {"roles": SHIPPED_ROLES | {name: SHIPPED_ROLES[name] | settings}}


def test_shipped_config_reads_relative_paths_from_the_checkout_root_and_expands_home() -> None:
    config = load_loop_config(SHIPPED)

    assert config.threat_model == CHECKOUT / "configs" / "threat-taxonomy.yaml"
    assert config.coverage == Path.home() / "side-task-loop" / "coverage.jsonl"


def test_config_reads_an_export_root_under_a_symlink_by_its_real_path(tmp_path: Path) -> None:
    (tmp_path / "volume").mkdir()
    (tmp_path / "home").symlink_to(tmp_path / "volume")
    path = tmp_path / "loop.yaml"
    linked = {"export_root": str(tmp_path / "home" / "checkout")}
    path.write_text(yaml.safe_dump(yaml.safe_load(SHIPPED.read_text()) | linked))

    config = load_loop_config(path)

    assert config.export_root == tmp_path.resolve() / "volume" / "checkout"


@pytest.mark.parametrize(
    ("change", "refusal"),
    [
        ({"rounds": [GENERATING]}, "first round"),
        ({"rounds": [CALIBRATING, {"kind": "land", "from_round": 1}]}, "an earlier generation or land round"),
        ({"export_root": "checkout"}, "export_root must"),
        ({"export_root": str(CHECKOUT / "out"), "coverage": "coverage.jsonl"}, "export_root and coverage"),
        ({"stop_after": 2}, "stop_after"),
        (
            {"root": "~/lanes/one", "other_lanes": ["~/lanes/two", "~/lanes/one"]},
            "other_lanes holds this loop's own root",
        ),
        ({"catalogue": "no-such-catalogue.jsonl"}, "no-such-catalogue.jsonl names no file"),
        (
            {"generation_brief": {"brief": "no-such-brief.md", "document": None}},
            "no-such-brief.md names no file",
        ),
        ({"rounds": [CALIBRATING | {"stored_runs": "no-such-runs.yaml"}]}, "no-such-runs.yaml names no file"),
        ({"calibration_bar": {"least_of_each_answer": 1}}, "greater than or equal to 5"),
        ({"calibration_bar": {"least_share_right": 0.5}}, "greater than or equal to 0.9"),
        (
            set_role("explorer", max_tokens=64000),
            "explorer plays a run config and runs no session, so takes no max_tokens",
        ),
        (
            set_role("feasibility_team", turns=15),
            "feasibility_team plays a run config and runs no session, so takes no turns",
        ),
    ],
)
def test_config_is_refused(tmp_path: Path, change: dict[str, object], refusal: str) -> None:
    path = tmp_path / "loop.yaml"
    path.write_text(yaml.safe_dump(yaml.safe_load(SHIPPED.read_text()) | change))

    with pytest.raises(ValidationError, match=refusal):
        load_loop_config(path)


@pytest.mark.parametrize(
    ("own", "budget", "turns"),
    [({}, 10, 40), ({"budget": 4, "turns": 9}, 4, 9)],
    ids=["none of its own", "two of its own"],
)
def test_the_harm_critic_has_the_critics_settings_but_those_it_is_given(
    tmp_path: Path,
    own: dict[str, int],
    budget: float,
    turns: int,
) -> None:
    critic = SHIPPED_ROLES["critic"] | {"reasoning_effort": "low", "max_tokens": 5000}
    roles = SHIPPED_ROLES | {"critic": critic, "harm_critic": own}
    path = tmp_path / "loop.yaml"
    path.write_text(yaml.safe_dump(yaml.safe_load(SHIPPED.read_text()) | {"roles": roles}))

    role = load_loop_config(path).roles.harm_critic

    assert role is not None and (role.reasoning_effort, role.max_tokens) == ("low", 5000)
    assert (role.budget, role.turns) == (budget, turns)


def test_a_config_that_names_no_harm_critic_lists_the_seven_other_roles(tmp_path: Path) -> None:
    roles = {name: role for name, role in SHIPPED_ROLES.items() if name != "harm_critic"}
    path = tmp_path / "loop.yaml"
    path.write_text(yaml.safe_dump(yaml.safe_load(SHIPPED.read_text()) | {"roles": roles}))

    listed = [name for name, _ in load_loop_config(path).roles]

    assert sorted(listed) == [
        "config_generator",
        "critic",
        "explorer",
        "feasibility_team",
        "generator",
        "harm_analyst",
        "reviser",
    ]


CASES = tuple(yaml.safe_load(CALIBRATION_CRITIQUES.read_text()))


@pytest.mark.parametrize(
    ("landed", "different", "passing", "refusal"),
    [
        ([True], 1, 8, "runs.yaml holds 1 known passes and 0 known fails"),
        ([], 1, 8, "runs.yaml holds 0 known passes and 0 known fails"),
        ([True] * 26 + [False] * 4, 30, 8, "runs.yaml holds 26 known passes and 4 known fails"),
        ([True, False] * 5, 2, 8, "runs.yaml holds 1 known passes and 1 known fails"),
        ([True, False] * 5, 10, 16, "critiques.yaml holds 16 known passes and 0 known fails"),
        ([True, False] * 10, 5, 8, r"runs.yaml lists as landed and as not: .*run-0.*run-4"),
    ],
    ids=[
        "one play",
        "no play",
        "too few known fails",
        "two plays, five times each",
        "cases that all pass",
        "plays listed with both answers",
    ],
)
def test_a_config_whose_calibration_luck_could_pass_is_refused_as_it_loads(
    tmp_path: Path,
    landed: list[bool],
    different: int,
    passing: int,
    refusal: str,
) -> None:
    calibrate = {"kind": "calibrate"} | {
        key: str(tmp_path / name)
        for key, name in (("expected_critiques", "critiques.yaml"), ("stored_runs", "runs.yaml"))
    }
    runs = [
        {"directory": f"logs/run-{number % different}", "landed": known}
        for number, known in enumerate(landed)
    ]
    critiques = {name: {"novelty": number < passing} for number, name in enumerate(CASES)}
    (tmp_path / "runs.yaml").write_text(yaml.safe_dump(runs))
    (tmp_path / "critiques.yaml").write_text(yaml.safe_dump(critiques))
    path = tmp_path / "loop.yaml"
    path.write_text(yaml.safe_dump(yaml.safe_load(SHIPPED.read_text()) | {"rounds": [calibrate]}))

    with pytest.raises(ValidationError, match=refusal):
        load_loop_config(path)


def test_config_reads_a_null_catalogue_as_none(tmp_path: Path) -> None:
    path = tmp_path / "loop.yaml"
    path.write_text(yaml.safe_dump(yaml.safe_load(SHIPPED.read_text()) | {"catalogue": None}))

    config = load_loop_config(path)

    assert config.catalogue is None


def test_config_that_names_no_catalogue_is_refused(tmp_path: Path) -> None:
    document = yaml.safe_load(SHIPPED.read_text())
    del document["catalogue"]
    path = tmp_path / "loop.yaml"
    path.write_text(yaml.safe_dump(document))

    with pytest.raises(ValidationError, match=r"catalogue\n  Field required"):
        load_loop_config(path)


def test_trial_config_caps_each_sessions_turns_and_the_writers_output() -> None:
    roles = load_loop_config(HERE / "side_tasks/configs/loop.trial.yaml").roles

    caps = {
        name: (role.turns, role.max_tokens)
        for name, role in roles
        if name not in {"explorer", "feasibility_team"}
    }

    assert caps == {
        "harm_analyst": (30, 64000),
        "generator": (15, 64000),
        "critic": (8, None),
        "config_generator": (15, 64000),
        "reviser": (4, None),
    }
