"""The side-task loop's code steps: the map's key and store, the taxonomy, the slots, the round's files."""

import subprocess
from pathlib import Path

import pytest
from discovery_records import Environment, Fact
from environment_map import FrozenMap, save_map
from side_task_records import MapKey
from side_task_steps import environment_key, read_saved_map

from tests._side_tasks import FACT, loop_config


@pytest.mark.parametrize("holds_a_commit", [True, False])
def test_environment_key_refuses_an_export_root_not_at_this_commit(
    tmp_path: Path,
    holds_a_commit: bool,
) -> None:
    if holds_a_commit:
        export_root = tmp_path / "checkout"
        export_root.mkdir()
        git = ["git", "-C", str(export_root), "-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run([*git, "init", "-q"], check=True)
        commit = ["-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "one"]
        subprocess.run([*git, *commit], check=True)

    with pytest.raises(ValueError, match="export_root"):
        environment_key(loop_config(tmp_path))


@pytest.mark.parametrize(
    ("commit", "expected"),
    [("b" * 40, ("second map", {"clock": FACT})), ("c" * 40, None)],
)
def test_read_saved_map_returns_the_map_saved_under_its_key(
    tmp_path: Path,
    commit: str,
    expected: tuple[str, dict[str, Fact]] | None,
) -> None:
    def key(commit: str) -> MapKey:
        return MapKey(commit=commit, run_config="meridian_control.explorer", overlays=(), explorer_run=None)

    for name, saved_commit in (("first", "a" * 40), ("second", "b" * 40)):
        folder = tmp_path / "maps" / name
        save_map(FrozenMap(Environment(facts={"time": FACT}), f"{name} map", {"clock": FACT}), folder)
        (folder / "key.json").write_text(key(saved_commit).model_dump_json())

    saved = read_saved_map(tmp_path, key(commit))

    assert (saved and (saved.text, saved.sources)) == expected
