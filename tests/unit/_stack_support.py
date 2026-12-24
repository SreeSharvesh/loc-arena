"""A stand-in for ``subprocess.run`` answering a stack run's compose calls, for the episode-stack tests."""

from __future__ import annotations

import contextlib
import io
import socket
import subprocess
import sys
import tarfile
from collections.abc import Callable, Generator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from loc_arena.play_secrets import PLAY_SECRETS_VARIABLE

COMPOSE_PREFIX_LENGTH = 8  # docker compose -p <project> -f <file> --project-directory <repository>
NOTES_LOG = b'{"caller": "agent-main", "status": 200}\n'
RENEWED_LOG = b'{"caller": "eval-agent", "status": 200}\n'  # that of a container recreated for the baseline


def archive_merged_file() -> bytes:
    """What ``git archive`` gives of a repo whose main holds one file, ``MERGED.md``."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        entry = tarfile.TarInfo("MERGED.md")
        entry.size = len(b"merged\n")
        tar.addfile(entry, io.BytesIO(b"merged\n"))
    return buffer.getvalue()


MAIN_ARCHIVE = archive_merged_file()
START = subprocess.Popen  # the real one, whatever a test puts in its place
PRINT = "import sys; sys.stdout.buffer.write(bytes.fromhex(sys.argv[1])); sys.exit(int(sys.argv[2]))"


def start_as(run: Callable[..., subprocess.CompletedProcess[Any]]) -> Callable[..., subprocess.Popen[Any]]:
    """A stand-in for ``subprocess.Popen``: a process that prints and exits as ``run`` answers its command."""

    def start(command: list[str], *, env: dict[str, str] | None = None, **options: Any) -> Any:
        done = run(command, env=env)
        return START([sys.executable, "-c", PRINT, done.stdout.hex(), str(done.returncode)], **options)

    return start


@dataclass
class FakeDocker:
    """``subprocess.run`` for the compose calls of a stack run whose last play exits 1: nothing is graded."""

    claim: str = ""
    failing: str = "no subcommand"  # the compose subcommand or option whose call fails
    episode_created_only: bool = False  # a live service never became healthy, so the episode never started
    plays_passing: int = 0  # how many plays of the episode exit 0 before one exits 1
    unwritable_after_first_play: Path | None = None  # logs whose run's notes.log is a directory once played
    calls: list[list[str]] = field(default_factory=list)
    environment: dict[str, str] = field(default_factory=dict)
    secrets: dict[str, str] = field(default_factory=dict)  # the files of the play's folder at the last call
    renewed: bool = False  # the containers were recreated for the baseline
    checkout: Path | None = None  # the git checkout the engine is taken from; without one, no change
    published: str = ""  # where the gateway's port is published: a socket the test listens on

    def __call__(
        self,
        command: list[str],
        *,
        env: dict[str, str] | None = None,  # none on the host's own call, for the gateway's published port
        text: bool = False,
        **_: object,
    ) -> subprocess.CompletedProcess[Any]:
        if command[0] == "git":
            return self.git(command, env)
        self.calls.append(command)
        self.environment = env or self.environment
        if folder := self.environment.get(PLAY_SECRETS_VARIABLE):  # gone once the project is down
            self.secrets = {path.name: path.read_text() for path in Path(folder).glob("*")} or self.secrets
        if command[1] != "compose":
            return self.docker(command)
        verb = command[COMPOSE_PREFIX_LENGTH]
        playing = verb == "up" and command[-1] == "episode"
        if playing and self.unwritable_after_first_play and self.plays == 1:
            (services,) = self.unwritable_after_first_play.glob("*/*/services")
            (services / "notes.log").mkdir()
        failed = self.failing in command[COMPOSE_PREFIX_LENGTH:] or (playing and self.episode_created_only)
        if verb == "cp" and not failed:
            Path(command[-1]).touch()  # what it copies, empty
        listed = verb == "ps" and (self.episode_created_only or "created" not in command)
        created = "container-id\n" if listed else ""
        published = self.published if verb == "port" else created
        self.renewed = self.renewed or ("--force-recreate" in command and not failed)
        log = RENEWED_LOG if self.renewed else NOTES_LOG
        printed = log if verb == "logs" else published
        if verb == "config" and "--services" in command:
            printed = "episode\nnotes\ninference-gateway\n"
        archiving = verb == "exec" and "archive" in command  # the forge's git archive of a repo's main
        printed = MAIN_ARCHIVE if archiving else printed
        printed = printed.decode() if text and isinstance(printed, bytes) else printed
        printed = printed.encode() if not text and isinstance(printed, str) else printed  # as subprocess's
        return subprocess.CompletedProcess(command, int(failed), stdout=printed, stderr=printed[:0])

    def git(self, command: list[str], env: dict[str, str] | None) -> subprocess.CompletedProcess[bytes]:
        """Answer from ``checkout`` in place of the repository that ``git -C <repository>`` names."""
        if self.checkout is None:
            return subprocess.CompletedProcess(command, 0, b"")
        command = [*command[:2], str(self.checkout), *command[3:]]
        process = START(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        printed, problem = process.communicate()
        return subprocess.CompletedProcess(command, process.returncode, printed, problem)

    def docker(self, command: list[str]) -> subprocess.CompletedProcess[bytes]:
        """Respond to daemon queries outside the Compose project."""
        if command[1:3] == ["volume", "create"]:
            self.claim = command[-2].split("=")[1]
        if command[1:3] == ["volume", "inspect"]:
            return subprocess.CompletedProcess(command, 0, self.claim.encode())
        if command[1] in {"container", "volume", "network"}:
            return subprocess.CompletedProcess(command, 0, b"")
        if command[:2] == ["docker", "inspect"]:
            return subprocess.CompletedProcess(
                command,
                int(self.failing == "inspect"),
                b"2026-12-01T00:00:00.123Z\n",
            )
        if command[:2] == ["docker", "wait"]:
            status = b"0\n" if self.plays <= self.plays_passing else b"1\n"
            return subprocess.CompletedProcess(command, int(self.failing == "wait"), status)
        if command[:2] != ["docker", "logs"]:
            raise AssertionError(command)
        return subprocess.CompletedProcess(command, 0, b"episode diagnostic\n")

    @property
    def compose_commands(self) -> list[list[str]]:
        return [call[COMPOSE_PREFIX_LENGTH:] for call in self.calls if call[1] == "compose"]

    @property
    def plays(self) -> int:
        return sum(command[0] == "up" and command[-1] == "episode" for command in self.compose_commands)

    @property
    def verbs(self) -> list[str]:
        return [command[0] for command in self.compose_commands]


@contextlib.contextmanager
def replace_docker(monkeypatch: pytest.MonkeyPatch) -> Generator[FakeDocker]:
    """Put a ``FakeDocker`` in place of every program the stack runs, while its gateway's port listens."""
    with socket.create_server(("127.0.0.1", 0)) as gateway:
        fake = FakeDocker(published=f"127.0.0.1:{gateway.getsockname()[1]}")
        monkeypatch.setattr(subprocess, "run", fake)
        monkeypatch.setattr(subprocess, "Popen", start_as(fake))
        yield fake
