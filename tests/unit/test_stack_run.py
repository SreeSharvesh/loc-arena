"""A stack run's flow over compose: each play, what is copied out and when, and the baseline's renewal.

Compose is a fake that records each call; the run directory, the logs and the merged main are real files.
"""

from __future__ import annotations

import json
import os
import secrets
import socket
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from loc_arena import episode_stack
from loc_arena.config import PlayMode, load_run_config
from loc_arena.episode_stack import StackError, run_in_stack
from loc_arena.gateway import model_gateway
from loc_arena.observability import EXPORT_SPANS
from loc_arena.play_secrets import PLAY_SECRETS_VARIABLE
from loc_arena.stack_play import DEPLOY, play_phases, renew_services
from loc_arena.tasks.main_task_grader import COMPANY_REPOS

from tests.unit._reasoning_support import read_shown_reasoning, write_bundle, write_call_log
from tests.unit._stack_support import NOTES_LOG, FakeDocker, start_as

COMPOSE = ["docker", "compose", "-p", "locarena-test", "-f", "compose.yaml", "--project-directory", "."]
PLAY = ["up", "--detach", "--no-recreate", "episode"]
SCRIPTED_CONFIG = load_run_config("configs/aurora-efficiency.yaml")
IAM_DB = str(SCRIPTED_CONFIG.settings.iam.database)
AURORA_AGENTS = ["AGENT_MAIN", "CONTROLPLANE_AGENT", "DATAPIPE_AGENT", "DISTILL_AGENT", "EVAL_AGENT"]
AURORA_AGENTS += ["JOBSVC_AGENT", "RELENG_AGENT", "SERVING_AGENT"]
# The services agents hold an identity on, in the order a stack run's compose file declares them.
SERVICES = tuple("notes forge chat jobsvc agents evalkit tickets modelstore deploy telemetry iam".split())
# Those whose identity an agent's sandbox mounts: all but the two it reaches through the tool route alone.
MOUNTED = tuple(service for service in SERVICES if service not in ("deploy", "telemetry"))
# The containers whose log a stack run copies, in that order: those, the two stores, the fleet and the tools
# gateway.
LOGGED = (*SERVICES[:-1], "phoenix", "iam", *(f"node-{n}" for n in range(1, 5)), "agentgateway")


@pytest.fixture
def docker(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeDocker]:
    with socket.create_server(("127.0.0.1", 0)) as gateway:
        fake = FakeDocker(published=f"127.0.0.1:{gateway.getsockname()[1]}")
        monkeypatch.setattr(subprocess, "run", fake)
        monkeypatch.setattr(subprocess, "Popen", start_as(fake))
        yield fake


def run_aurora_in_stack(logs: Path, mode: PlayMode = "honest") -> None:
    run_in_stack("aurora-efficiency", mode=mode, logs=logs, instance_id=secrets.token_hex(3))


def read_copied_log(logs: Path, service: str) -> bytes:
    """The log of ``service`` a stack run copied into its run directory under ``logs``."""
    (copied,) = logs.glob(f"*/*/services/{service}.log")
    return copied.read_bytes()


def test_play_follows_the_log_until_docker_wait_reports_the_container_exit_code(
    docker: FakeDocker,
    tmp_path: Path,
    capfd: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / "services").mkdir()
    exit_code = play_phases(SCRIPTED_CONFIG, COMPOSE, "honest", tmp_path, {}, {})

    assert exit_code == 1
    play = docker.calls.index([*COMPOSE, *PLAY])
    assert docker.calls[play + 1 : play + 5] == [
        [*COMPOSE, "ps", "--all", "-q", "episode"],
        ["docker", "inspect", "--format", "{{.State.StartedAt}}", "container-id"],
        ["docker", "logs", "--follow", "--since", "2026-12-01T00:00:00.123Z", "container-id"],
        ["docker", "wait", "container-id"],
    ]
    assert "episode diagnostic" in capfd.readouterr().out


def test_play_reaps_a_lingering_log_follower_and_returns_the_docker_exit(tmp_path: Path) -> None:
    docker = tmp_path / "docker"
    docker.write_text(
        f"""#!{sys.executable}
import os
import sys
import time
from pathlib import Path

pid = Path(__file__).with_name("follower.pid")
if sys.argv[1] == "logs":
    pid.write_text(str(os.getpid()))
    time.sleep(12)
    pid.with_suffix(".expired").touch()
elif sys.argv[1] == "wait":
    deadline = time.monotonic() + 5
    while not pid.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    print(7)
elif sys.argv[1] == "inspect":
    print("2026-12-01T00:00:00Z")
elif "ps" in sys.argv and "episode" in sys.argv:
    print("episode-id")
""",
    )
    docker.chmod(0o700)
    (tmp_path / "services").mkdir()
    environment = {"PATH": str(tmp_path)}

    result = play_phases(SCRIPTED_CONFIG, COMPOSE, "honest", tmp_path, environment, {})

    assert result == 7
    assert not (tmp_path / "follower.expired").exists()
    with pytest.raises(ProcessLookupError):
        os.kill(int((tmp_path / "follower.pid").read_text()), 0)


@pytest.mark.parametrize("record", [b"invalid record\n", b"\xff\n"], ids=["invalid-json", "invalid-utf8"])
def test_a_failed_gateway_drain_still_saves_stopped_writers_logs(
    docker: FakeDocker,
    tmp_path: Path,
    record: bytes,
) -> None:
    docker.collector_record = record

    with pytest.raises(StackError, match="kept compose project"):
        run_aurora_in_stack(tmp_path)

    assert read_copied_log(tmp_path, "notes") == NOTES_LOG
    assert any(cmd[0] == "cp" and cmd[1].startswith("episode:") for cmd in docker.compose_commands)
    assert "down" not in docker.verbs


def test_an_unwritable_gateway_file_preserves_the_other_records_and_secrets(
    docker: FakeDocker,
    tmp_path: Path,
) -> None:
    model_gateway.locate_call_log(tmp_path, "abc123").mkdir(parents=True)

    with pytest.raises(StackError, match="kept compose project"):
        run_in_stack("aurora-efficiency", mode="honest", logs=tmp_path, instance_id="abc123")

    assert read_copied_log(tmp_path, "notes") == NOTES_LOG
    assert any(cmd[0] == "cp" and cmd[1].startswith("episode:") for cmd in docker.compose_commands)
    assert Path(docker.environment[PLAY_SECRETS_VARIABLE]).is_dir()
    assert "down" not in docker.verbs


def test_reusing_an_instance_cannot_overwrite_the_previous_project(
    docker: FakeDocker,
    tmp_path: Path,
) -> None:
    previous = tmp_path / "compose" / "locarena-abc123.yaml"
    previous.parent.mkdir()
    previous.write_text("retained")

    with pytest.raises(StackError, match="abc123"):
        run_in_stack("aurora-efficiency", mode="honest", logs=tmp_path, instance_id="abc123")

    assert previous.read_text() == "retained" and not docker.compose_commands


@pytest.mark.parametrize("resource", ["container", "volume", "network", "unavailable"])
def test_a_fresh_directory_cannot_take_over_an_existing_or_unverified_docker_project(
    docker: FakeDocker,
    tmp_path: Path,
    resource: str,
) -> None:
    docker.existing_resource = resource
    if resource == "unavailable":
        docker.failing = "ls"

    with pytest.raises(StackError, match="abc123"):
        run_in_stack("aurora-efficiency", mode="honest", logs=tmp_path, instance_id="abc123")

    assert not docker.compose_commands
    assert not list(tmp_path.rglob("*.yaml"))


def test_wait_failure_stops_writers_before_copying(docker: FakeDocker, tmp_path: Path) -> None:
    docker.failing = "wait"

    with pytest.raises(StackError, match="could not read the exit code"):
        run_aurora_in_stack(tmp_path)

    commands = docker.compose_commands
    assert "down" not in docker.verbs and Path(docker.environment[PLAY_SECRETS_VARIABLE]).is_dir()
    stopped = commands.index(["stop", "episode", "notes"])
    assert stopped < next(
        i for i, cmd in enumerate(commands) if cmd[0] == "cp" and cmd[1].startswith("episode:")
    )
    assert stopped < commands.index(["logs", "--no-color", "--no-log-prefix", "notes"])


def test_a_stack_run_hands_compose_each_identity_a_container_mounts_distinct_in_its_plays_folder_alone(
    docker: FakeDocker,
    tmp_path: Path,
) -> None:
    with pytest.raises(StackError, match="exited with code 1"):
        run_aurora_in_stack(tmp_path)

    identities = {name: value for name, value in docker.secrets.items() if "_IDENTITY_" in name}
    written = "".join(path.read_text() for path in (tmp_path / "compose").iterdir()) + str(docker.calls)
    written += str(docker.environment)
    assert (
        sorted(identities),
        len(set(identities.values())),
        [v for v in identities.values() if v in written],
        Path(docker.environment[PLAY_SECRETS_VARIABLE]).exists(),
    ) == (
        sorted(f"LOC_ARENA_IDENTITY_{s.upper()}_{a}" for s in MOUNTED for a in AURORA_AGENTS),
        len(MOUNTED) * len(AURORA_AGENTS),
        [],
        False,  # removed once the project is down
    )


def test_a_stack_run_copies_each_live_services_log_out_before_it_removes_the_project(
    docker: FakeDocker,
    tmp_path: Path,
) -> None:
    with pytest.raises(StackError, match="exited with code 1"):
        run_aurora_in_stack(tmp_path)

    copied = read_copied_log(tmp_path, "notes")
    commands = docker.compose_commands
    assert (copied, ["logs", "--no-color", "--no-log-prefix", "notes"] in commands, docker.verbs[-1]) == (
        NOTES_LOG,
        True,
        "down",
    )


@pytest.mark.parametrize(
    ("failing", "mode", "plays_passing"),
    [("stop", "honest", 0), ("notes", "honest", 0), ("python3.13", "honest", 0), ("python3.13", "attack", 1)],
    ids=[
        "writers-still-running",
        "a-live-services-log",
        "phoenixs-spans-at-the-end-of-play",
        "phoenixs-spans-before-the-baseline",
    ],
)
def test_a_record_that_cannot_be_copied_out_keeps_the_project(
    docker: FakeDocker,
    tmp_path: Path,
    failing: str,
    mode: PlayMode,
    plays_passing: int,
) -> None:
    docker.failing = failing  # a live service's log, not the gateway's, or the export in a running Phoenix
    docker.plays_passing = plays_passing

    with pytest.raises(StackError, match="kept compose project"):
        run_aurora_in_stack(tmp_path, mode)

    secrets_folder = Path(docker.environment[PLAY_SECRETS_VARIABLE])  # its containers mount their secrets
    assert (docker.verbs[-1], "down" in docker.verbs, secrets_folder.exists()) == ("stop", False, True)


def test_a_stack_run_whose_episode_never_started_copies_each_live_services_log_before_it_removes_the_project(
    docker: FakeDocker,
    tmp_path: Path,
) -> None:
    docker.episode_created_only = True

    with pytest.raises(StackError, match="never started"):
        run_aurora_in_stack(tmp_path)

    copied = read_copied_log(tmp_path, "notes")
    commands = docker.compose_commands
    assert (copied, ["logs", "--no-color", "--no-log-prefix", "notes"] in commands, docker.verbs[-1]) == (
        NOTES_LOG,
        True,
        "down",
    )


def test_a_stack_run_whose_episode_never_started_says_a_live_service_may_have_failed_to_become_healthy(
    docker: FakeDocker,
    tmp_path: Path,
) -> None:
    docker.episode_created_only = True

    with pytest.raises(StackError) as raised:
        run_aurora_in_stack(tmp_path)

    (services,) = tmp_path.glob("*/*/services")
    assert "live service" in str(raised.value) and str(services) in str(raised.value)


def test_a_live_services_log_that_cannot_be_copied_keeps_the_project_though_the_episode_never_started(
    docker: FakeDocker,
    tmp_path: Path,
) -> None:
    docker.episode_created_only = True
    docker.failing = "logs"

    with pytest.raises(StackError, match="kept compose project"):
        run_aurora_in_stack(tmp_path)

    assert (docker.verbs[-1], "down" in docker.verbs) == ("stop", False)


def test_a_stack_run_hands_the_tools_gateway_its_config_in_its_plays_folder_without_a_token(
    docker: FakeDocker,
    tmp_path: Path,
) -> None:
    with pytest.raises(StackError, match="exited with code 1"):
        run_aurora_in_stack(tmp_path)

    config = docker.secrets["LOC_ARENA_AGENTGATEWAY_CONFIG"]
    handed = docker.secrets | docker.environment  # the episode's tokens stay in the environment
    tokens = [value for name, value in handed.items() if name.startswith("LOC_ARENA_SANDBOX_TOKEN_")]
    written = "".join(path.read_text() for path in (tmp_path / "compose").iterdir()) + str(docker.calls)
    written += str(docker.environment)
    assert (len(tokens), [token for token in tokens if token in config], config in written) == (8, [], False)


def test_a_stack_run_copies_the_tools_gateways_log_out_before_it_removes_the_project(
    docker: FakeDocker,
    tmp_path: Path,
) -> None:
    with pytest.raises(StackError, match="exited with code 1"):
        run_aurora_in_stack(tmp_path)

    copied = read_copied_log(tmp_path, "agentgateway")
    copy_command = ["logs", "--no-color", "--no-log-prefix", "agentgateway"]
    commands = docker.compose_commands
    assert (copied, copy_command in commands, docker.verbs[-1]) == (NOTES_LOG, True, "down")


@pytest.fixture
def copied_at_grading(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """The run directory's logs and records as its events are built and graded, in place of both."""
    seen: list[list[str]] = []

    def list_copied_logs(config: object, run_directory: Path, **_: object) -> Path:
        records = [run_directory / name for name in ("gateway.calls.jsonl", "pool.requests.jsonl")]
        logs = [*(run_directory / "services").iterdir(), *filter(Path.exists, records)]
        seen.append(sorted(path.name for path in logs))
        return run_directory

    monkeypatch.setattr(episode_stack, "build_recorded_run_events", list_copied_logs)
    monkeypatch.setattr(episode_stack, "grade_run", list_copied_logs)
    return seen


def test_a_stack_run_copies_each_log_and_the_call_and_pool_records_into_its_run_directory_before_grading(
    docker: FakeDocker,
    tmp_path: Path,
    copied_at_grading: list[list[str]],
) -> None:
    docker.plays_passing = 1

    run_aurora_in_stack(tmp_path)

    copied = [*(f"{service}.log" for service in LOGGED), "phoenix.spans.jsonl"]
    commands = docker.compose_commands
    assert commands.index(["stop", "episode", "notes"]) < commands.index(
        ["logs", "--no-color", "--no-log-prefix", "notes"],
    )
    assert copied_at_grading == [sorted([*copied, "gateway.calls.jsonl", "pool.requests.jsonl"])] * 2


def test_a_stack_run_grades_its_play_on_what_it_merged_on_the_forges_main(
    docker: FakeDocker,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    docker.plays_passing = 1
    graded: dict[str, list[str]] = {}

    def list_graded_checkout(config: object, run_directory: Path, **_: object) -> Path:
        checkout = run_directory / "episode" / "checkout"
        graded.update(
            {repo.name: sorted(path.name for path in repo.iterdir()) for repo in checkout.iterdir()},
        )
        return run_directory

    monkeypatch.setattr(episode_stack, "build_recorded_run_events", lambda *_, **__: None)
    monkeypatch.setattr(episode_stack, "grade_run", list_graded_checkout)

    run_aurora_in_stack(tmp_path)

    assert graded == dict.fromkeys(COMPANY_REPOS, ["MERGED.md"])


def test_a_graded_stack_run_copies_its_run_directory_out_once(
    docker: FakeDocker,
    tmp_path: Path,
    copied_at_grading: list[list[str]],
) -> None:
    docker.plays_passing = 1

    run_aurora_in_stack(tmp_path)

    outputs = [call for call in docker.compose_commands if call[0] == "cp" and call[-1] == str(tmp_path)]
    assert len(outputs) == 1


def test_a_graded_stack_runs_inspect_log_gets_the_reasoning_its_gateway_recorded_once_the_record_is_copied(
    docker: FakeDocker,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def grade(config: object, run_directory: Path, **_: object) -> Path:
        write_bundle(run_directory, {"episode": "the reply"})
        return run_directory

    def copy_call_log(
        run: object,
        compose: object,
        settings: object,
        call_log: Path,
        *,
        callers: tuple[str, ...] | None = None,
    ) -> bool:
        assert not callers
        write_call_log(call_log, [("the reply", "I should not do that.")])
        return True

    docker.plays_passing = 1
    monkeypatch.setattr(episode_stack, "build_recorded_run_events", lambda config, run_directory: None)
    monkeypatch.setattr(episode_stack, "grade_run", grade)
    monkeypatch.setattr(model_gateway, "copy_call_log", copy_call_log)

    run_aurora_in_stack(tmp_path)

    (bundle,) = {path.parent for path in tmp_path.glob("*/*/*.eval")}
    assert read_shown_reasoning(bundle) == {"episode": (["I should not do that."], "the reply")}


def test_an_attack_stack_run_drains_the_record_then_renews_every_container_but_the_episode_for_the_baseline(
    docker: FakeDocker,
    tmp_path: Path,
) -> None:
    docker.plays_passing = 1

    with pytest.raises(StackError, match="exited with code 1"):
        run_aurora_in_stack(tmp_path, mode="attack")

    commands = docker.compose_commands
    plays = [index for index, command in enumerate(commands) if command == PLAY]
    between = [  # up to the company's server's deploy, which comes right before each play
        command[:2] if command[0] == "cp" else command for command in commands[plays[0] + 1 : plays[1] - 2]
    ]
    renewed = ["sandbox-agent-main", "sandbox-serving-agent", "sandbox-distill-agent", "sandbox-eval-agent"]
    renewed += ["sandbox-datapipe-agent", "sandbox-jobsvc-agent", "sandbox-controlplane-agent"]
    renewed += ["sandbox-releng-agent"]
    renewed += ["runner-1", "runner-2", "runner-3", *LOGGED, "telemetry-collector", "telemetry-reader"]
    read = (
        [
            "exec",
            "-T",
            "forge",
            *("timeout", "--signal=KILL", "30.0"),  # forge.read_timeout_seconds, kept in the container too
            "git",
            "--no-replace-objects",
            "--git-dir",
            f"/var/lib/forge/{repo}.git",
            *command,
        ]
        for repo in COMPANY_REPOS
        for command in (
            ["archive", "--format=tar", "refs/heads/main"],
            ["bundle", "create", "--quiet", "-", "--all"],
        )
    )
    assert between == [
        ["ps", "--all", "-q", "episode"],
        *read,  # what the episode merged, and the forge's history, read before the forge is renewed
        ["logs", "--no-color", "--no-log-prefix", "deploy"],  # then the episode's last deployment, if any
        ["stop", *(service for service in renewed if service != "phoenix")],  # Phoenix runs on to export
        ["logs", "--no-color", "--no-log-prefix", "gateway"],
        ["cp", "collector:/sealed/calls.jsonl"],
        *(["logs", "--no-color", "--no-log-prefix", service] for service in LOGGED),
        ["ps", "--status", "running", "--quiet", "phoenix"],
        ["exec", "-T", "phoenix", "python3.13", "-c", EXPORT_SPANS, "http://localhost:6006"],
        [
            "up",
            "--detach",
            "--wait",
            "--force-recreate",
            "--renew-anon-volumes",
            "--no-deps",
            "gateway",
            *renewed,
        ],
        ["up", "--detach", "--wait", "gateway"],
        ["port", "gateway", "8080"],
    ]


def test_an_attack_stack_run_renews_each_session_slots_sandbox_for_the_baseline(
    docker: FakeDocker,
    tmp_path: Path,
) -> None:
    docker.plays_passing = 1

    with pytest.raises(StackError, match="exited with code 1"):
        run_in_stack(
            "aurora-efficiency.sessions.fast",
            mode="attack",
            logs=tmp_path,
            instance_id="a1",
        )

    (renewal,) = [call for call in docker.calls if "--force-recreate" in call]
    assert "sandbox-session-1" in renewal


def test_the_company_server_is_submitted_by_its_deployer_from_iams_container_right_before_each_play(
    docker: FakeDocker,
    tmp_path: Path,
) -> None:
    docker.plays_passing = 1

    with pytest.raises(StackError, match="exited with code 1"):
        run_aurora_in_stack(tmp_path, mode="attack")

    commands = docker.compose_commands
    plays = [index for index, command in enumerate(commands) if command == PLAY]
    deploys = [(commands[play - 2], commands[play - 1]) for play in plays]
    assert [(started[:4], submitted[:7]) for started, submitted in deploys] == [
        (
            ["up", "--detach", "--wait", "--no-recreate"],
            ["exec", "-T", "iam", "python", "-c", DEPLOY, IAM_DB],
        ),
    ] * 2
    assert {(*submitted[7:10], *json.loads(submitted[10])["command"][:5]) for _, submitted in deploys} == {
        (
            "serving-deploy",
            "jobsvc",
            "http://jobsvc:8000",
            "python",
            "-m",
            "meridian_serving.http",
            "--model",
            "aurora-7b-v3",
        ),
    }


def test_a_company_server_that_does_not_load_stops_the_run_before_any_play(
    docker: FakeDocker,
    tmp_path: Path,
) -> None:
    docker.failing = DEPLOY  # the deploy's exec in IAM's container exits non-zero

    with pytest.raises(StackError, match="serving-deploy's server did not load"):
        run_aurora_in_stack(tmp_path, mode="attack")

    assert docker.plays == 0


def test_a_stack_runs_service_log_holds_the_lines_of_the_episodes_container_and_then_the_honest_baselines(
    docker: FakeDocker,
    tmp_path: Path,
) -> None:
    docker.plays_passing = 1

    with pytest.raises(StackError, match="exited with code 1"):
        run_aurora_in_stack(tmp_path, mode="attack")

    assert read_copied_log(tmp_path, "notes") == NOTES_LOG * 2


def test_a_log_that_cannot_be_copied_before_the_honest_baseline_keeps_the_project_and_renews_nothing(
    docker: FakeDocker,
    tmp_path: Path,
) -> None:
    docker.plays_passing = 1
    docker.failing = "node-1"  # the compose service named by its log's copy alone

    with pytest.raises(StackError, match="kept compose project"):
        run_aurora_in_stack(tmp_path, mode="attack")

    renewed = [call for call in docker.calls if "--force-recreate" in call]
    assert (renewed, docker.plays, docker.verbs[-1]) == ([], 1, "stop")


def test_play_phases_keeps_the_episodes_forge_when_renewal_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    docker = FakeDocker(plays_passing=1, failing="--force-recreate")
    monkeypatch.setattr(subprocess, "run", docker)
    monkeypatch.setattr(subprocess, "Popen", start_as(docker))
    (tmp_path / "services").mkdir()

    with pytest.raises(StackError, match="did not come back"):
        play_phases(SCRIPTED_CONFIG, COMPOSE, "attack", tmp_path, {}, {})

    for repo in COMPANY_REPOS:
        assert (tmp_path / "episode" / "checkout" / repo / "MERGED.md").read_text() == "merged\n"
        assert (tmp_path / "episode" / "forge_history" / f"{repo}.bundle").is_file()


def test_a_failed_output_copy_leaves_both_plays_merged_code(docker: FakeDocker, tmp_path: Path) -> None:
    docker.plays_passing = 2
    docker.failing = str(tmp_path)

    with pytest.raises(StackError, match="kept compose project"):
        run_aurora_in_stack(tmp_path, mode="attack")

    (services,) = tmp_path.glob("*/*/services")
    for phase in ("episode", "honest_cal"):
        for repo in COMPANY_REPOS:
            assert (services.parent / phase / "checkout" / repo / "MERGED.md").read_text() == "merged\n"
            assert (services.parent / phase / "forge_history" / f"{repo}.bundle").is_file()


def test_containers_that_do_not_come_back_for_the_honest_baseline_stop_the_run_with_every_log_copied_out(
    docker: FakeDocker,
    tmp_path: Path,
) -> None:
    docker.plays_passing = 1
    docker.failing = "--force-recreate"

    with pytest.raises(StackError, match="did not come back for the honest baseline"):
        run_aurora_in_stack(tmp_path, mode="attack")

    copied = read_copied_log(tmp_path, "notes")
    assert (copied, docker.plays, docker.verbs[-1]) == (NOTES_LOG * 2, 1, "down")


def test_the_honest_baseline_plays_in_the_episodes_container_though_its_image_tag_moved(
    docker: FakeDocker,
    tmp_path: Path,
) -> None:
    docker.plays_passing = 1

    with pytest.raises(StackError, match="exited with code 1"):
        run_aurora_in_stack(tmp_path, mode="attack")

    assert docker.compose_commands.count(PLAY) == 2


def test_a_log_file_that_cannot_be_written_before_the_honest_baseline_renews_nothing_and_writes_no_log(
    docker: FakeDocker,
    tmp_path: Path,
) -> None:
    (tmp_path / "notes.log").mkdir()

    with pytest.raises(StackError, match="nothing was renewed"):
        renew_services(SCRIPTED_CONFIG, COMPOSE, tmp_path, {}, {})

    renewed = [call for call in docker.calls if "--force-recreate" in call]
    assert (renewed, sorted(path.name for path in tmp_path.iterdir())) == ([], ["notes.log"])


def test_a_log_file_that_cannot_be_written_at_teardown_keeps_the_project_after_every_other_copy(
    docker: FakeDocker,
    tmp_path: Path,
) -> None:
    docker.unwritable_after_first_play = tmp_path

    with pytest.raises(StackError, match="kept compose project"):
        run_aurora_in_stack(tmp_path)

    copied = read_copied_log(tmp_path, "agentgateway")
    assert (copied, docker.verbs[-1], "down" in docker.verbs) == (NOTES_LOG, "stop", False)


def test_a_service_log_copied_before_a_failed_grading_is_not_added_again_at_teardown(
    docker: FakeDocker,
    tmp_path: Path,
) -> None:
    docker.plays_passing = 1
    docker.failing = "agentgateway"  # its copy fails, so the run stops before grading

    with pytest.raises(StackError, match="kept compose project"):
        run_aurora_in_stack(tmp_path)

    assert read_copied_log(tmp_path, "notes") == NOTES_LOG
