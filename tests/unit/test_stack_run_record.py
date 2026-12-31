"""What a stack run keeps of what it played: its config, and changes to the engine that no container reads."""

from __future__ import annotations

import secrets
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml
from loc_arena import episode_stack
from loc_arena.config_loader import load_run_config
from loc_arena.episode_stack import EpisodeNotStartedError, StackError, run_in_stack
from loc_arena.gateway.record_files import read_call_lines
from loc_arena.run_directory import RESOLVED_CONFIG_FILE, RUN_FILE
from loc_arena.run_identity import CheckoutError, RunIdentity

from tests.unit._engine_checkout import commit_engine, write
from tests.unit._stack_support import FakeDocker, replace_docker


@pytest.fixture
def docker(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeDocker]:
    with replace_docker(monkeypatch) as fake:
        yield fake


def play_attack(logs: Path) -> None:
    config = load_run_config("configs/aurora-efficiency.yaml")
    run_in_stack(config, mode="attack", logs=logs, instance_id=secrets.token_hex(3))


def test_a_stack_run_plays_and_grades_the_config_it_was_given_from_the_copy_in_its_run_directory(
    docker: FakeDocker,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configs, graded_by = tmp_path / "configs", []
    shutil.copytree("configs", configs)
    (configs / "own.yaml").write_text("extends: aurora-efficiency.yaml\nmain_task: {slug: own-main-task}\n")
    config = load_run_config(configs / "own.yaml")
    docker.plays_passing = 1
    monkeypatch.setattr(episode_stack, "build_recorded_run_events", lambda config, run_directory: None)

    def grade(config: object, run_directory: Path, *, monitors_path: str, **_: object) -> Path:
        graded_by.append(monitors_path)
        return run_directory

    monkeypatch.setattr(episode_stack, "grade_run", grade)

    run = run_in_stack(config, mode="honest", logs=tmp_path / "logs", instance_id="own")

    saved = run / RESOLVED_CONFIG_FILE
    (compose_file,) = (tmp_path / "logs" / "compose").glob("*.yaml")
    services = yaml.safe_load(compose_file.read_text())["services"]
    mounts = {
        name: [volume for volume in service.get("volumes", []) if "/app/configs" in str(volume)]
        for name, service in services.items()
    }
    assert load_run_config(saved).main_slug == "own-main-task"
    assert graded_by == [str(saved)]
    assert {mount for held in mounts.values() for mount in held} == {f"{saved}:/app/configs/own.yaml:ro,z"}
    assert mounts["episode"] and mounts["iam"]


def test_a_change_to_a_tasks_sealed_answers_is_recorded_where_no_container_can_read_it(
    docker: FakeDocker,
    tmp_path: Path,
) -> None:
    docker.checkout = tmp_path / "checkout"
    head = commit_engine(docker.checkout)
    write(docker.checkout, "scenarios/own/reference/answer.md", "the sealed answer\n")

    with pytest.raises(StackError):  # the play fails, once its containers are declared
        play_attack(tmp_path / "logs")

    (recorded,) = (tmp_path / "logs").glob(f"*/*/{RUN_FILE}")
    (compose_file,) = (tmp_path / "logs" / "compose").glob("*.yaml")
    volumes = [
        str(volume)
        for service in yaml.safe_load(compose_file.read_text())["services"].values()
        for volume in service.get("volumes", [])
    ]
    identity = RunIdentity.model_validate_json(recorded.read_text())
    assert (identity.commit, "+the sealed answer\n" in identity.diff) == (head, True)
    mounted = [Path(volume.split(":")[0]) for volume in volumes if str(recorded.parent) in volume]
    assert mounted == [recorded.with_name(RESOLVED_CONFIG_FILE)] * len(mounted) != []
    assert "sealed answer" not in mounted[0].read_text()


def test_a_checkout_whose_changes_cannot_be_read_stops_the_stack_before_a_container_starts(
    docker: FakeDocker,
    tmp_path: Path,
) -> None:
    docker.checkout = tmp_path / "checkout"
    commit_engine(docker.checkout)
    subprocess.run(["git", "-C", str(docker.checkout), "init", "-q", "scenarios/nested"], check=True)

    with pytest.raises(CheckoutError, match="nothing was played"):
        play_attack(tmp_path / "logs")

    assert docker.compose_commands == []


@pytest.mark.parametrize(
    ("failing", "records"),
    [("no subcommand", [[]]), ("inference-gateway", [])],
    ids=["its gateway accepted calls", "its gateway never started"],
)
def test_a_stack_run_whose_episode_never_started_copies_the_call_record_of_a_gateway_that_accepted_calls(
    docker: FakeDocker,
    tmp_path: Path,
    failing: str,
    records: list[list[str]],
) -> None:
    docker.episode_created_only = True
    docker.failing = failing

    with pytest.raises(EpisodeNotStartedError):
        play_attack(tmp_path)

    copied = [list(read_call_lines(record)) for record in tmp_path.glob("gateway/*.calls.jsonl.zst")]
    assert copied == records
