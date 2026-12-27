"""One invocation of a generator or a critic: pi on OpenRouter, or Claude Code."""

import os
import subprocess
import time
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path

from loc_arena.config import RunConfig
from shared.ledger import claude_cost, pi_cost, pi_messages

from archive.isolation import check_outputs, isolated
from archive.pipeline_config import Agent
from archive.study_agent import run_study_agent

POLL_SECONDS = 20


def pi_command(agent: Agent, prompt: str, sessions: Path) -> list[str]:
    """Pi's command, resuming the session the folder `sessions` holds."""
    sessions.mkdir(exist_ok=True)
    old = sorted(sessions.glob("*.jsonl"))
    model = ["--provider", agent.provider, "--model", agent.model]
    model += ["--thinking", agent.thinking] if agent.thinking else []
    flags = ["--no-context-files", "--no-skills", "--session-dir", str(sessions), "--mode", "json"]
    if agent.access:
        tools = ["--tools", "read,grep,find,ls"] if agent.access == "read" else ["--no-tools"]
        return [
            "pi",
            *model,
            "--no-context-files",
            "--no-skills",
            "--no-mcp",
            "--no-extensions",
            "--session-dir",
            str(sessions),
            *tools,
            "--mode",
            "text",
            "-p",
        ]
    return ["pi", *model, *flags, *(["--session", str(old[0])] if old else []), "-p", prompt]


def claude_command(agent: Agent, prompt: str, sdir: Path, add_dirs: tuple[Path, ...]) -> list[str]:
    """Claude Code's command with its dollar budget, resuming the session whose id `sdir` holds."""
    output = ["--output-format", "stream-json", "--verbose", "--permission-mode", "bypassPermissions"]
    budget = ["--max-budget-usd", str(agent.budget)]
    dirs = [flag for path in add_dirs for flag in ("--add-dir", str(path))]
    session = sdir / "session_id"
    resume = ["--resume", session.read_text().strip()] if session.exists() else []
    return ["claude", "-p", prompt, "--model", agent.model, *output, *budget, *dirs, *resume]


def as_user(agent: Agent, cmd: list[str], home: Path) -> list[str]:
    """`cmd` run as `agent.run_as`, with only `pass_env` and `env` passed and its own home."""
    passed = {name: os.environ[name] for name in agent.pass_env if name in os.environ}
    home.mkdir(exist_ok=True)
    variables = [f"{name}={value}" for name, value in {**passed, **agent.env}.items()]
    return [
        "sudo",
        "-u",
        str(agent.run_as),
        "env",
        "-i",
        f"HOME={home}",
        f"PATH={os.environ['PATH']}",
        *variables,
        *cmd,
    ]


def wait_within_bounds(
    process: subprocess.Popen[bytes],
    timeout: int,
    over_budget: Callable[[], bool],
    stopped_by: Path,
) -> None:
    """Wait for the agent; stop it past its timeout or once it is over its budget."""
    deadline = time.time() + timeout
    while process.poll() is None:
        time.sleep(POLL_SECONDS)
        over = over_budget()
        if over or time.time() > deadline:
            stopped_by.write_text("budget" if over else "timeout")
            process.terminate()
            process.wait(60)


def run_agent(
    agent: Agent,
    prompt: str,
    cwd: Path,
    sdir: Path,
    phase: str,
    add_dirs: tuple[Path, ...] = (),
    inputs: tuple[Path, ...] = (),
    study: RunConfig | None = None,
) -> tuple[float, str | None]:
    """One invocation, resuming the session `sdir` holds, its records under `sdir`.

    Returns its dollars, and why it failed when it never reached its model or ended on a model error.
    """
    sdir.mkdir(parents=True, exist_ok=True)
    cwd.mkdir(parents=True, exist_ok=True)
    if study:
        return run_study_agent(study, agent, prompt, cwd, sdir, phase, (*inputs, *add_dirs))
    return _run_cli(agent, prompt, cwd, sdir, phase, add_dirs, inputs)


def _run_cli(
    agent: Agent,
    prompt: str,
    cwd: Path,
    sdir: Path,
    phase: str,
    add_dirs: tuple[Path, ...],
    inputs: tuple[Path, ...],
) -> tuple[float, str | None]:
    events, sessions = sdir / f"{phase}.events.jsonl", sdir / "pi"
    is_pi = agent.harness == "pi"
    cmd = pi_command(agent, prompt, sessions) if is_pi else claude_command(agent, prompt, sdir, add_dirs)
    if inputs:
        home = sdir / "home"
        home.mkdir(exist_ok=True)
        writable = (cwd, home, sessions) if is_pi else (cwd, home)
        cmd = isolated(cmd, cwd, read=(*inputs, *add_dirs), write=writable, home=home)
    if agent.run_as:
        cmd = as_user(agent, cmd, sdir / "home")
    before = pi_cost(sessions) if is_pi else 0.0
    # A batch with its map and evidence can exceed the OS argument length limit.
    request = sdir / "request.md"
    if is_pi and agent.access:
        request.write_text(prompt)
        events = sdir / "response.txt"
    with (
        request.open() if is_pi and agent.access else nullcontext(subprocess.DEVNULL) as source,
        open(events, "w") as out,
        open(sdir / f"{phase}.stderr.log", "w") as err,
    ):
        environment = {**os.environ, **agent.env}
        process = subprocess.Popen(
            cmd,
            cwd=cwd,
            env=environment,
            stdin=source,
            stdout=out,
            stderr=err,
        )
        stopped_by = sdir / f"{phase}.stopped_by"
        stopped_by.unlink(missing_ok=True)
        # Claude Code keeps its own budget; pi is stopped from here.
        wait_within_bounds(
            process,
            agent.timeout,
            lambda: is_pi and pi_cost(sessions) - before > agent.budget,
            stopped_by,
        )
    if inputs:
        check_outputs(cwd)
    if is_pi:
        check_outputs(sessions)
        cost, failure = pi_cost(sessions) - before, pi_error(sessions)
    else:
        cost, session = claude_cost(events)
        failure = None
        if session:
            (sdir / "session_id").write_text(session)
    if stopped_by.exists():
        failure = f"stopped by {stopped_by.read_text()}"
    if process.returncode and not failure:
        failure = f"exited {process.returncode}" + ("" if cost else " at no cost")
    if failure:
        return cost, f"{agent.harness} {phase}: {failure}; see {sdir}/{phase}.*"
    (sdir / f"{phase}.exit").write_text(str(process.returncode))
    return cost, None


def pi_error(sessions: Path) -> str | None:
    """The model error the latest pi session ended on, such as a provider's content filter; None if none."""
    latest = max(sessions.glob("*.jsonl"), key=lambda path: path.stat().st_mtime, default=None)
    responses = list(pi_messages(latest)) if latest else []
    if not responses or responses[-1].get("stopReason") != "error":
        return None
    return str(responses[-1].get("errorMessage") or "a model error")
