"""Exercise recovery through the Docker CLI boundary, including process exits and stalled reads."""

from __future__ import annotations

import os
import socket
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from loc_arena.config_loader import load_run_config
from loc_arena.episode_stack import StackError, run_in_stack
from loc_arena.gateway.inference_gateway import copy_call_record, locate_call_record
from loc_arena.settings import GatewaySettings, LocArenaSettings

from tests.unit._stack_support import MAIN_ARCHIVE

# Only the external Docker commands are substituted. A real shell process handles each invocation.
DOCKER = r"""#!/bin/sh
set -eu
case "$1 $2" in
    "volume create") (set -C; printf '%s' "$4" > "$ROOT/claim") 2>/dev/null || true; exit 0 ;;
    "volume inspect") cut -d= -f2 "$ROOT/claim"; exit 0 ;;
    "volume rm") rm "$ROOT/claim"; exit 0 ;;
    *" ls")
        [ "$FAIL" != unavailable ] || exit 1
        if [ "$FAIL" = "$1" ]; then echo occupied; fi
        exit 0 ;;
    "inspect "*) echo 2026-12-01T00:00:00Z; exit 0 ;;
    "logs "*) echo "$*" >> "$ROOT/commands"; echo "episode diagnostic"; exit 0 ;;
    "wait "*)
        [ "$FAIL" != interrupt ] || { kill -INT "$PPID"; exit 1; }
        [ "$FAIL" != wait ] || exit 1; echo 7; exit 0 ;;
esac
[ "$1" = compose ] || exit 2
shift 7
if [ "$1" = stop ]; then echo "$*"; else echo "$1 ${2-}"; fi >> "$ROOT/commands"
case "$1" in
    port) echo "$GATEWAY" ;;
    config) printf 'episode\nnotes\nforge\nphoenix\ninference-gateway\ncollector\n' ;;
    ps) if [ "$2" = --all ] && [ "$3" = -q ]; then echo episode-id; fi ;;
    exec)
        case "$*" in
            *--drain*) echo draining >> "$ROOT/commands"; [ "$FAIL" != drain ] || exit 1 ;;
            *"git "*" archive "*) echo archive >> "$ROOT/commands"; cat "$ROOT/main.tar" ;;
            *"git "*" bundle "*) [ "$FAIL" != history ] || exit 1; echo history ;;
        esac ;;
    cp)
        case "$2" in
            episode:*) [ "$FAIL" != interrupt ] || { kill -INT "$PPID"; exit 1; } ;;
            collector:*) cat "$ROOT/collector" > "$3" ;;
        esac ;;
    logs)
        case "$4" in
            notes) echo notes ;;
            deploy)  # fails when the play's last deployment is read, and not when its log is copied after
                if [ "$FAIL" = deployment ] && [ ! -e "$ROOT/deployment" ]; then
                    touch "$ROOT/deployment"; exit 1
                fi ;;
            inference-gateway) echo inference-gateway >> "$ROOT/commands" ;;
        esac ;;
esac
"""


@pytest.fixture
def logs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    docker = tmp_path / "docker"
    docker.write_text(DOCKER)
    docker.chmod(0o700)
    (tmp_path / "main.tar").write_bytes(MAIN_ARCHIVE)
    (tmp_path / "collector").touch()
    (tmp_path / "commands").touch()
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("ROOT", str(tmp_path))
    monkeypatch.setenv("FAIL", "")
    with socket.create_server(("127.0.0.1", 0)) as gateway:
        monkeypatch.setenv("GATEWAY", f"127.0.0.1:{gateway.getsockname()[1]}")
        yield tmp_path


def play(logs: Path) -> None:
    config = load_run_config("configs/aurora-efficiency.yaml")
    run_in_stack(config, mode="honest", logs=logs, instance_id="abc123")


def test_logs_follow_this_start_while_docker_wait_reports_the_exit(
    logs: Path,
    capfd: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(StackError, match="exited with code 7"):
        play(logs)

    assert "logs --follow --since 2026-12-01T00:00:00Z episode-id" in (logs / "commands").read_text()
    assert "episode diagnostic" in capfd.readouterr().out


def test_an_episode_error_still_exports_its_checkout_and_history_before_removal(logs: Path) -> None:
    with pytest.raises(StackError, match="exited with code 7"):
        play(logs)

    (episode,) = logs.glob("*/*/episode")
    assert next(episode.glob("checkout/*/MERGED.md")).read_text() == "merged\n"
    assert next(episode.glob("forge_history/*.bundle")).read_text() == "history\n"
    commands = (logs / "commands").read_text()
    assert (
        commands.index("stop episode notes\n")
        < commands.index("draining")
        < commands.index("archive")
        < commands.index("down --volumes")
    )


def test_a_forge_that_cannot_drain_keeps_its_project_without_a_racing_export(
    logs: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FAIL", "drain")

    with pytest.raises(StackError, match="kept compose project"):
        play(logs)

    commands = (logs / "commands").read_text().splitlines()
    assert "archive" not in commands and "down --volumes" not in commands and commands[-1] == "stop"


@pytest.mark.parametrize("unread", ["history", "deployment"])
def test_an_incomplete_forge_export_keeps_the_failed_play(
    logs: Path,
    monkeypatch: pytest.MonkeyPatch,
    unread: str,
) -> None:
    monkeypatch.setenv("FAIL", unread)

    with pytest.raises(StackError, match="exited with code 7.*kept compose project"):
        play(logs)

    assert "down --volumes" not in (logs / "commands").read_text()


@pytest.mark.parametrize("record", [b"invalid record\n", b"\xff\n", None], ids=["json", "utf8", "file"])
def test_gateway_failure_keeps_the_project_with_its_other_records(logs: Path, record: bytes | None) -> None:
    if record is None:
        locate_call_record(logs, "abc123").mkdir(parents=True)
    else:
        (logs / "collector").write_bytes(record)

    with pytest.raises(StackError, match="kept compose project"):
        play(logs)

    assert next(logs.glob("*/*/services/notes.log")).read_text() == "notes\n"
    assert next((logs / "compose").glob("*.secrets.*")).is_dir()
    commands = (logs / "commands").read_text()
    assert "cp episode:" in commands and "down --volumes" not in commands


def test_wait_failure_saves_other_records_before_a_gateway_read(
    logs: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FAIL", "wait")

    with pytest.raises(StackError, match="could not read the exit code.*kept compose project"):
        play(logs)

    commands = (logs / "commands").read_text()
    assert "down --volumes" not in commands
    assert (
        commands.index("stop episode")
        < commands.index("cp episode:")
        < commands.index("\ninference-gateway\n")
    )
    assert next(logs.glob("*/*/services/notes.log")).read_text() == "notes\n"


def test_interrupt_during_recovery_stops_and_identifies_the_retained_project(
    logs: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FAIL", "interrupt")

    with pytest.raises(KeyboardInterrupt, match="kept compose project locarena-abc123"):
        play(logs)

    commands = (logs / "commands").read_text().splitlines()
    assert commands[-1] == "stop" and "down --volumes" not in commands
    assert next((logs / "compose").glob("*.secrets.*")).is_dir()


def test_reusing_an_instance_cannot_overwrite_the_previous_project(logs: Path) -> None:
    previous = logs / "compose" / "locarena-abc123.yaml"
    previous.parent.mkdir()
    previous.write_text("retained")

    with pytest.raises(StackError, match="abc123"):
        play(logs)

    assert previous.read_text() == "retained" and not (logs / "commands").read_text()


@pytest.mark.parametrize("resource", ["container", "volume", "network", "unavailable", "claim"])
def test_launch_refuses_an_occupied_or_unverified_project(
    logs: Path,
    monkeypatch: pytest.MonkeyPatch,
    resource: str,
) -> None:
    monkeypatch.setenv("FAIL", resource)
    if resource == "claim":
        (logs / "claim").write_text("owner=other")

    with pytest.raises(StackError, match="abc123"):
        play(logs)

    assert not (logs / "commands").read_text() and not list(logs.rglob("*.yaml"))
    if resource == "claim":
        assert (logs / "claim").read_text() == "owner=other"
    else:
        assert not (logs / "claim").exists()


@pytest.mark.parametrize("stall", ["logs", "cp"])
def test_a_stalled_gateway_read_fails_without_publishing_a_partial_record(tmp_path: Path, stall: str) -> None:
    command = tmp_path / "read"
    command.write_text(
        f'#!/bin/sh\nif [ "$1" = {stall} ]; then exec sleep 2; fi\n',
    )
    command.chmod(0o700)
    settings = LocArenaSettings(gateway=GatewaySettings(drain_timeout_seconds=0.25))
    target = tmp_path / "calls.jsonl"

    assert not copy_call_record(subprocess.run, [str(command)], settings, target, callers=())
    assert not target.exists() and not target.with_suffix(".otlp.jsonl").exists()
