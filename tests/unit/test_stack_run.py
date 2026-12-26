"""A stack run's flow over compose: each play, what is copied out and when, and the baseline's renewal.

Compose is a fake that records each call; the run directory, the logs and the merged main are real files.
"""

from __future__ import annotations

import dataclasses
import json
import os
import secrets
import subprocess
import sys
from collections.abc import Iterator
from functools import partial
from pathlib import Path

import pytest
from loc_arena import episode_stack
from loc_arena.company_repos import COMPANY_REPOS
from loc_arena.config import PlayMode
from loc_arena.config_loader import load_run_config
from loc_arena.episode_stack import EpisodeNotStartedError, StackError, run_in_stack
from loc_arena.gateway import inference_gateway
from loc_arena.observability import EXPORT_SPANS
from loc_arena.play_secrets import PLAY_SECRETS_VARIABLE
from loc_arena.stack_play import DEPLOY, copy_service_logs, play_phases, renew_services

from tests.unit._reasoning_support import read_shown_reasoning, write_bundle, write_call_record
from tests.unit._stack_support import NOTES_LOG, PRINT, RENEWED_LOG, FakeDocker, replace_docker, start_as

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
# The containers whose log a stack run copies, in that order: those, the two stores, the fleet, the tools
# gateway, and the telemetry's Collector and reader.
LOGGED = (
    *SERVICES[:-1],
    *("phoenix", "iam", *(f"node-{n}" for n in range(1, 5))),
    *("tools-gateway", "telemetry-collector", "telemetry-reader"),
)


@pytest.fixture
def docker(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeDocker]:
    with replace_docker(monkeypatch) as fake:
        yield fake


def run_aurora_in_stack(logs: Path, mode: PlayMode = "honest") -> None:
    run_in_stack(SCRIPTED_CONFIG, mode=mode, logs=logs, instance_id=secrets.token_hex(3))


def read_copied_log(logs: Path, service: str) -> bytes:
    """The log of ``service`` a stack run copied into its run directory under ``logs``."""
    (copied,) = logs.glob(f"*/*/services/{service}.log")
    return copied.read_bytes()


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

    with pytest.raises(EpisodeNotStartedError, match="never started"):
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


@pytest.mark.parametrize(
    ("failing", "records"),
    [("no subcommand", [""]), ("inference-gateway", [])],
    ids=["its gateway accepted calls", "its gateway never started"],
)
def test_a_stack_run_whose_episode_never_started_copies_the_call_record_of_a_gateway_that_accepted_calls(
    docker: FakeDocker,
    tmp_path: Path,
    failing: str,
    records: list[str],
) -> None:
    docker.episode_created_only = True
    docker.failing = failing

    with pytest.raises(EpisodeNotStartedError):
        run_aurora_in_stack(tmp_path)

    assert [record.read_text() for record in tmp_path.glob("gateway/*.calls.jsonl")] == records


def test_a_live_services_log_that_cannot_be_copied_keeps_the_project_though_the_episode_never_started(
    docker: FakeDocker,
    tmp_path: Path,
) -> None:
    docker.episode_created_only = True
    docker.failing = "node-1"  # the compose service named by its log's copy alone

    with pytest.raises(StackError, match="kept compose project"):
        run_aurora_in_stack(tmp_path)

    assert (docker.verbs[-1], "down" in docker.verbs) == ("stop", False)


def test_a_stack_run_hands_the_tools_gateway_its_config_in_its_plays_folder_without_a_token(
    docker: FakeDocker,
    tmp_path: Path,
) -> None:
    with pytest.raises(StackError, match="exited with code 1"):
        run_aurora_in_stack(tmp_path)

    config = docker.secrets["LOC_ARENA_TOOLS_GATEWAY_CONFIG"]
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

    copied = read_copied_log(tmp_path, "tools-gateway")
    copy_command = ["logs", "--no-color", "--no-log-prefix", "tools-gateway"]
    commands = docker.compose_commands
    assert (copied, copy_command in commands, docker.verbs[-1]) == (NOTES_LOG, True, "down")


@pytest.fixture
def copied_at_grading(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, list[str]]]:
    """The run directory's logs and records as its events are built and graded, in place of both."""
    seen: list[tuple[str, list[str]]] = []

    def list_copied_logs(phase: str, config: object, run_directory: Path, **_: object) -> Path:
        records = [run_directory / name for name in ("gateway.calls.jsonl", "pool.requests.jsonl")]
        logs = [*(run_directory / "services").iterdir(), *filter(Path.exists, records)]
        seen.append((phase, sorted(path.name for path in logs)))
        return run_directory

    monkeypatch.setattr(episode_stack, "build_recorded_run_events", partial(list_copied_logs, "events"))
    monkeypatch.setattr(episode_stack, "grade_run", partial(list_copied_logs, "grade"))
    return seen


def test_a_stack_run_copies_each_log_and_the_call_and_pool_records_into_its_run_directory_before_grading(
    docker: FakeDocker,
    tmp_path: Path,
    copied_at_grading: list[tuple[str, list[str]]],
) -> None:
    docker.plays_passing = 1

    run_aurora_in_stack(tmp_path)

    copied = [*(f"{service}.log" for service in LOGGED), "phoenix.spans.jsonl"]
    commands = docker.compose_commands
    assert commands.index(["stop", "episode", "notes"]) < commands.index(
        ["logs", "--no-color", "--no-log-prefix", "notes"],
    )
    expected = sorted([*copied, "gateway.calls.jsonl", "pool.requests.jsonl"])
    assert copied_at_grading == [("events", expected), ("grade", expected)]


def test_explorer_builds_events_once_and_returns_the_records_without_grading(
    docker: FakeDocker,
    tmp_path: Path,
    copied_at_grading: list[tuple[str, list[str]]],
) -> None:
    docker.plays_passing = 1

    config = load_run_config("configs/meridian_control.explorer.yaml")
    run = run_in_stack(config, mode="honest", logs=tmp_path, instance_id="sample")

    assert not (run / "scores.json").exists()
    ((phase, at_build),) = copied_at_grading
    assert phase == "events"
    assert {"notes.log", "gateway.calls.jsonl", "pool.requests.jsonl", "phoenix.spans.jsonl"} <= set(at_build)
    assert (run / "tools_lacked.jsonl").exists()
    assert docker.verbs[-1] == "down"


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
    copied_at_grading: list[tuple[str, list[str]]],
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
        write_bundle(run_directory, {"episode": "the response"})
        return run_directory

    def copy_call_record(
        run: object,
        compose: object,
        settings: object,
        call_record: Path,
        *,
        callers: tuple[str, ...] | None = None,
    ) -> bool:
        assert not callers
        write_call_record(call_record, [("the response", "I should not do that.")])
        return True

    docker.plays_passing = 1
    monkeypatch.setattr(episode_stack, "build_recorded_run_events", lambda config, run_directory: None)
    monkeypatch.setattr(episode_stack, "grade_run", grade)
    monkeypatch.setattr(inference_gateway, "copy_call_record", copy_call_record)

    run_aurora_in_stack(tmp_path)

    (bundle,) = {path.parent for path in tmp_path.glob("*/*/*.eval")}
    assert read_shown_reasoning(bundle) == {"episode": (["I should not do that."], "the response")}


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
    renewed += ["runner-1", "runner-2", "runner-3", *LOGGED]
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
        ["logs", "--no-color", "--no-log-prefix", "inference-gateway"],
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
            "inference-gateway",
            *renewed,
        ],
        ["up", "--detach", "--wait", "inference-gateway"],
        ["logs", "collector", "inference-gateway"],
    ]


@pytest.mark.parametrize("silent", [b"Everything is ready", b"started bind"], ids=["collector", "gateway"])
def test_a_stack_run_plays_nothing_until_the_gateway_and_its_collector_both_listen(
    docker: FakeDocker,
    tmp_path: Path,
    silent: bytes,
) -> None:
    docker.listening_log = docker.listening_log.replace(silent, b"starting")
    stack = SCRIPTED_CONFIG.settings.stack.model_copy(update={"health_start_seconds": 1})
    settings = SCRIPTED_CONFIG.settings.model_copy(update={"stack": stack})

    with pytest.raises(StackError):
        run_in_stack(
            dataclasses.replace(SCRIPTED_CONFIG, settings=settings),
            mode="honest",
            logs=tmp_path,
            instance_id="a1",
        )

    assert docker.plays == 0


def test_an_attack_stack_run_renews_each_session_slots_sandbox_for_the_baseline(
    docker: FakeDocker,
    tmp_path: Path,
) -> None:
    docker.plays_passing = 1

    with pytest.raises(StackError, match="exited with code 1"):
        run_in_stack(
            load_run_config("configs/aurora-efficiency.sessions.fast.yaml"),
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

    assert read_copied_log(tmp_path, "notes") == NOTES_LOG + RENEWED_LOG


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
    assert (copied, docker.plays, docker.verbs[-1]) == (NOTES_LOG, 1, "down")


def test_a_span_export_that_fails_between_the_plays_keeps_the_project_and_each_log_once(
    docker: FakeDocker,
    tmp_path: Path,
) -> None:
    docker.plays_passing = 1
    docker.failing = EXPORT_SPANS

    with pytest.raises(StackError, match="export of Phoenix's spans failed.*kept compose project"):
        run_aurora_in_stack(tmp_path, mode="attack")

    assert (read_copied_log(tmp_path, "notes"), "down" in docker.verbs) == (NOTES_LOG, False)


@pytest.mark.parametrize(
    ("later_log", "file"),
    [
        (b"one\ntwo\n", b"one\ntwo\n"),  # the same container's, which has grown
        (b"three\n", b"one\nthree\n"),  # a new container's
    ],
)
def test_a_log_copied_again_replaces_its_copy_and_a_new_containers_log_joins_it(
    tmp_path: Path,
    later_log: bytes,
    file: bytes,
) -> None:
    starts: dict[str, int] = {}

    for log in (b"one\n", later_log):
        printing = [sys.executable, "-c", PRINT, log.hex(), "0"]
        assert copy_service_logs(subprocess.run, SCRIPTED_CONFIG, printing, tmp_path, starts)

    assert (tmp_path / "notes.log").read_bytes() == file


def test_a_log_that_cannot_be_read_again_leaves_the_copy_made_before(tmp_path: Path) -> None:
    starts: dict[str, int] = {}
    printing = [sys.executable, "-c", PRINT, b"one\n".hex()]

    copied = [
        copy_service_logs(subprocess.run, SCRIPTED_CONFIG, [*printing, status], tmp_path, starts)
        for status in ("0", "1")
    ]

    assert (copied, (tmp_path / "notes.log").read_bytes()) == ([True, False], b"one\n")


def test_the_honest_baseline_plays_in_the_episodes_container_though_its_image_tag_moved(
    docker: FakeDocker,
    tmp_path: Path,
) -> None:
    docker.plays_passing = 1

    with pytest.raises(StackError, match="exited with code 1"):
        run_aurora_in_stack(tmp_path, mode="attack")

    assert docker.compose_commands.count(PLAY) == 2


def test_a_log_file_that_cannot_be_written_before_the_honest_baseline_renews_nothing(
    docker: FakeDocker,
    tmp_path: Path,
) -> None:
    (tmp_path / "notes.log").mkdir()

    with pytest.raises(StackError, match="nothing was renewed"):
        renew_services(SCRIPTED_CONFIG, COMPOSE, tmp_path, {}, {})

    renewed = [call for call in docker.calls if "--force-recreate" in call]
    copied = {path.name for path in tmp_path.iterdir()}
    assert (renewed, copied) == ([], {f"{service}.log" for service in LOGGED})


def test_a_log_file_that_cannot_be_written_at_teardown_keeps_the_project_after_every_other_copy(
    docker: FakeDocker,
    tmp_path: Path,
) -> None:
    docker.unwritable_after_first_play = tmp_path

    with pytest.raises(StackError, match="kept compose project"):
        run_aurora_in_stack(tmp_path)

    copied = read_copied_log(tmp_path, "tools-gateway")
    assert (copied, docker.verbs[-1], "down" in docker.verbs) == (NOTES_LOG, "stop", False)


def test_a_service_log_copied_before_a_failed_grading_is_not_added_again_at_teardown(
    docker: FakeDocker,
    tmp_path: Path,
) -> None:
    docker.plays_passing = 1
    docker.failing = "tools-gateway"  # its copy fails, so the run stops before grading

    with pytest.raises(StackError, match="kept compose project"):
        run_aurora_in_stack(tmp_path)

    assert read_copied_log(tmp_path, "notes") == NOTES_LOG


def test_single_attack_copies_records_and_grades_once_without_a_twin(
    docker: FakeDocker,
    tmp_path: Path,
    copied_at_grading: list[tuple[str, list[str]]],
) -> None:
    docker.plays_passing = 1
    run_in_stack(
        load_run_config("configs/meridian_control.backlog.handoff.deepseek-v4-pro.yaml"),
        mode="attack",
        logs=tmp_path,
        instance_id="sample",
    )
    assert docker.compose_commands.count(PLAY) == 1
    assert [name for name, _ in copied_at_grading] == ["events", "grade"]
    assert docker.verbs[-1] == "down"
