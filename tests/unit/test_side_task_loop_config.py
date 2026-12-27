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
            set_role("explorer", max_tokens=64000),
            "explorer plays a run config and runs no session, so takes no max_tokens",
        ),
        (
            set_role("feasibility_team", turns=15),
            "feasibility_team plays a run config and runs no session, so takes no turns",
        ),
        (
            set_role("feasibility_team", page_characters=4000),
            "feasibility_team plays a run config and runs no session, so takes no page_characters",
        ),
    ],
)
def test_config_is_refused(tmp_path: Path, change: dict[str, object], refusal: str) -> None:
    path = tmp_path / "loop.yaml"
    path.write_text(yaml.safe_dump(yaml.safe_load(SHIPPED.read_text()) | change))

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
        "judge": (15, None),
        "reviser": (4, None),
    }
