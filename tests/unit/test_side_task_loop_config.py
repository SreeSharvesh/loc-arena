"""The side-task loop's config file, as load_loop_config reads it."""

from pathlib import Path

import pytest
import yaml
from pipeline_config import CHECKOUT, HERE
from pydantic import ValidationError
from side_task_loop_config import load_loop_config

SHIPPED = HERE / "side_task_loop.yaml"
GENERATING = {"kind": "generate", "targets": "hostable_objectives", "tasks_per_target": 1}
CALIBRATING = yaml.safe_load(SHIPPED.read_text())["rounds"][0]


def test_shipped_config_reads_relative_paths_from_the_checkout_root_and_expands_home() -> None:
    config = load_loop_config(SHIPPED)

    assert config.threat_model == CHECKOUT / "configs" / "threat-taxonomy.yaml"
    assert config.coverage == Path.home() / "side-task-loop" / "coverage.jsonl"


@pytest.mark.parametrize(
    ("change", "refusal"),
    [
        ({"rounds": [GENERATING]}, "first round"),
        ({"rounds": [CALIBRATING, {"kind": "land", "from_round": 1}]}, "an earlier generation or land round"),
        ({"export_root": "checkout"}, "export_root must"),
        ({"export_root": str(CHECKOUT / "out"), "coverage": "coverage.jsonl"}, "export_root and coverage"),
        ({"stop_after": 2}, "stop_after"),
        ({"catalogue": "no-such-catalogue.jsonl"}, "no-such-catalogue.jsonl names no file"),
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
