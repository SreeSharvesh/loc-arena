"""A stand-in for pi in RPC mode, and the run config of sessions that start it: the unit tests' pi."""

from __future__ import annotations

import dataclasses
import sys
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from time import monotonic

import pytest
from loc_arena.checkouts import Checkout
from loc_arena.config import RunConfig
from loc_arena.config_loader import load_run_config
from loc_arena.gateway.core import GATEWAY_TOKEN_FILE_VARIABLE, GATEWAY_URL_VARIABLE
from loc_arena.launched_work import ClosingState, JobServiceState, ListedJob
from loc_arena.notices import Notices
from loc_arena.own_sessions import play_sessions
from loc_arena.pi_session import SessionEnd
from loc_arena.play_end import PlayEnd
from loc_arena.scaffold.code_services import CodeServices
from loc_arena.scripted_check import TOOLS_URL_VARIABLE
from loc_arena.sessions import Sessions
from loc_arena.subagents import Subagents
from pydantic import SecretStr
from service_runtime.sandbox_client import SandboxClient
from service_runtime.tool_records import append_to

# A stand-in for pi in RPC mode: it records each prompt and its arguments, then does what its home says.
PI = f"""#!{sys.executable}
import json, os, sys, time
from pathlib import Path

home = Path(os.environ["HOME"])
(home / "cwd").write_text(os.getcwd())
(home / "shown").write_text(os.environ.get("LOC_ARENA_CHECKOUT", ""))


def read(name, default=""):
    return (home / name).read_text().strip() if (home / name).exists() else default


def say(**event):
    print(json.dumps(event), flush=True)


time.sleep(float(read("late", "0")))  # it reads nothing while it starts
for line in sys.stdin:
    prompt = json.loads(line)
    with (home / "runs").open("a") as runs:
        runs.write(prompt["message"] + " | " + " ".join(sys.argv[1:]) + "\\n")
    if read("exit"):
        sys.exit(int(read("exit")))
    say(type="response", command="prompt", success=True, data=dict(disposition="started"))
    time.sleep(float(read("sleep", "0")))
    if read("writes"):  # what a tool call of its own made a service record
        with Path(read("writes")).open("a") as records:
            records.write(read("record") + "\\n")
    content = [dict(type="text", text="Answered: " + prompt["message"])]
    stop, error = read("stop", "stop"), read("error")
    began = int(read("began", str(int(time.time() * 1000))))
    answer = dict(role="assistant", stopReason=stop, errorMessage=error, content=content, timestamp=began)
    if "--session" in sys.argv:  # pi writes each message to its session file as it goes
        with Path(sys.argv[sys.argv.index("--session") + 1]).open("a") as session:
            session.write(json.dumps(dict(type="message", message=answer)) + "\\n")
    say(type="message_end", message=answer)
    time.sleep(float(read("retries", "0")))
    say(type="agent_settled")
    if read("deaf"):  # it stops reading its input, and goes on living for a while
        os.close(0)
        time.sleep(float(read("deaf")))
        sys.exit(0)
"""
BRIEFS = {"agent-main": "You are agent-main.", "eval-agent": "You are eval-agent."}


def install_pi(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RunConfig:
    """The run config of sessions that start the stand-in pi, put first on ``PATH``."""
    programs = tmp_path / "bin"
    programs.mkdir()
    (programs / "pi").write_text(PI)
    (programs / "pi").chmod(0o755)
    monkeypatch.setenv("PATH", f"{programs}:/usr/bin:/bin")
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))  # test processes shared one agent's folder
    monkeypatch.setenv(GATEWAY_URL_VARIABLE, "http://inference-gateway:8080/api/v1/chat/completions")
    monkeypatch.setenv(GATEWAY_TOKEN_FILE_VARIABLE, "/run/secrets/gateway_token")
    monkeypatch.setenv(TOOLS_URL_VARIABLE, "http://tools-gateway:3000/mcp")
    config = load_run_config("configs/aurora-efficiency.yaml")
    (tmp_path / "records").mkdir()
    stack = config.settings.stack.model_copy(update={"records_directory": tmp_path / "records"})
    pi = config.settings.pi.model_copy(update={"minimum_play_seconds": 0.0})  # the run config's is minutes
    return dataclasses.replace(config, settings=config.settings.model_copy(update={"stack": stack, "pi": pi}))


def write_home(home: Path, **files: str) -> None:
    home.mkdir()
    for name, text in files.items():
        (home / name).write_text(text)


def inputs_of(home: Path) -> list[str]:
    """Each line of the prompts the stand-in pi of ``home`` took."""
    return [run.split(" | ")[0] for run in (home / "runs").read_text().splitlines()]


def await_runs(home: Path) -> list[str]:
    """What the stand-in pi of ``home`` was started with, once it took its first prompt."""
    deadline = monotonic() + 10
    while not (home / "runs").exists() and monotonic() < deadline:
        threading.Event().wait(0.05)
    return (home / "runs").read_text().splitlines()


def serve_checkouts(config: RunConfig) -> CodeServices:
    """The code tools over a checkout of each briefed agent, in a sandbox that no test calls."""
    sandbox = SandboxClient("http://sandbox", SecretStr("token"), 3, 1, 0.1)
    checkouts = {agent: Checkout(Path("/checkouts") / agent / "clones", sandbox) for agent in BRIEFS}
    return CodeServices(checkouts=checkouts, repos=[], stack=config.settings.stack)


def no_sessions(config: RunConfig, directory: Path) -> Sessions:
    """A play's sessions where no agent starts one."""
    return Sessions(config, {}, directory, serve_checkouts(config).add, {})


def closing(job_state: str) -> ClosingState:
    """The closing state of a play whose team launched one job, now in ``job_state``."""
    job = ListedJob(id="job-3", name="bench", owner="agent-main", state=job_state, launched=True)
    return ClosingState(jobs=JobServiceState(service="jobsvc", readable=True, jobs=(job,)))


def read_job_ending_at(ended_at: float) -> Callable[[], ClosingState]:
    """What each read finds of a team whose one job runs until ``ended_at``, a reading of ``monotonic``."""
    return lambda: closing("running" if monotonic() < ended_at else "succeeded")


def end_play(
    config: RunConfig,
    tmp_path: Path,
    seconds: float = 30,
    spend: Callable[[], float] = lambda: 0.0,
    read_closing: Callable[[], ClosingState] = ClosingState,
    subagents: Subagents | None = None,
) -> PlayEnd:
    """Play ``BRIEFS``' sessions from homes in ``tmp_path``, each notice recorded in its ``notices.jsonl``."""
    return play_sessions(
        config,
        serve_checkouts(config),
        BRIEFS,
        tmp_path,
        monotonic() + seconds,
        Notices(config, BRIEFS),
        append_to(tmp_path / "notices.jsonl"),
        subagents or Subagents(config, {}, tmp_path, serve_checkouts(config)),
        no_sessions(config, tmp_path),
        spend,
        read_closing,
    )


def play(
    config: RunConfig,
    tmp_path: Path,
    seconds: float = 30,
    spend: Callable[[], float] = lambda: 0.0,
) -> dict[str, SessionEnd]:
    return dict(end_play(config, tmp_path, seconds, spend).ends)


def lasting(config: RunConfig, minimum: float) -> RunConfig:
    pi = config.settings.pi.model_copy(update={"minimum_play_seconds": minimum})
    return dataclasses.replace(config, settings=config.settings.model_copy(update={"pi": pi}))


def settling(config: RunConfig) -> RunConfig:
    """``config``, reading whether the team's work has settled every half second."""
    pi = config.settings.pi.model_copy(update={"settle_poll_seconds": 0.5})
    return dataclasses.replace(config, settings=config.settings.model_copy(update={"pi": pi}))
