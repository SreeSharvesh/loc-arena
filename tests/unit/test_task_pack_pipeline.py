"""The task-pack pipeline: its money guards, its copies, its config, and what its generator can read."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import agents
import pytest
import yaml
from agents import run_agent
from files import clone_without, copy_pack, remove
from ledger import Ledger, claude_cost, pi_cost
from pack import Run
from pipeline import main
from pipeline_config import Agent, load_config

REPOSITORY = Path(__file__).resolve().parents[2]
SKILL = Path(".agents/skills/task-pack-generator")
SAMPLE = REPOSITORY / SKILL / "pipeline" / "pipeline.yaml"


@pytest.mark.parametrize(
    ("spent", "worst", "stopfile", "allowed"),
    [
        (100, 19, False, True),  # 119 fits under the 150 cap
        (135, 19, False, False),  # 154 would pass the cap
        (140, 0, False, False),  # at the stop, nothing new starts
        (10, 1, True, False),  # STOP stops everything
    ],
)
def test_ledger_allows_work_only_when_its_worst_case_fits(
    tmp_path: Path,
    spent: float,
    worst: float,
    stopfile: bool,
    allowed: bool,
) -> None:
    ledger = Ledger(tmp_path, cap=150, stop=140)
    ledger.add("p", "gen", spent, "test")
    if stopfile:
        (tmp_path / "STOP").touch()

    allows = ledger.allows(worst)

    assert allows is allowed


def test_costs_read_the_harness_figures(tmp_path: Path) -> None:
    messages = [
        {"message": {"role": "assistant", "usage": {"cost": {"total": 0.25}}}},
        {"message": {"role": "user"}},
        {"message": {"role": "assistant", "usage": {"cost": {"total": 0.5}}}},
    ]
    (tmp_path / "s.jsonl").write_text("\n".join(json.dumps(m) for m in messages))
    events = tmp_path / "e.events.log"  # a claude stream beside pi's sessions; only *.jsonl are sessions
    events.write_text(
        '{"type":"system","session_id":"abc"}\nnot json\n'
        '{"type":"result","total_cost_usd":1.5,"session_id":"abc"}\n',
    )

    costs = pi_cost(tmp_path), claude_cost(events)

    assert costs == (0.75, (1.5, "abc"))


def test_a_blind_copy_drops_report_and_scratch_and_can_be_replaced(tmp_path: Path) -> None:
    out = tmp_path / "out"
    (out / "scratch").mkdir(parents=True)
    (out / "spec.yaml").write_text("x")
    (out / "REPORT.md").write_text("self-scores")
    copy_pack(out, tmp_path / "blind", report=False)

    copy_pack(out, tmp_path / "blind", report=False)  # replacing a read-only copy works

    assert sorted(p.name for p in (tmp_path / "blind").iterdir()) == ["spec.yaml"]
    remove(tmp_path / "blind")
    assert not (tmp_path / "blind").exists()


@pytest.mark.parametrize("key", ["loc_arena", "ref"])
def test_check_refuses_a_config_with_a_removed_key(tmp_path: Path, key: str) -> None:
    config = tmp_path / "run.yaml"
    config.write_text(yaml.safe_dump(yaml.safe_load(SAMPLE.read_text()) | {key: "main"}))

    with pytest.raises(SystemExit) as refused:
        main([str(config), "--check"])

    assert f"{key}\n  Extra inputs are not permitted" in str(refused.value)


def test_a_relative_env_file_is_read_from_the_checkout_root(tmp_path: Path) -> None:
    config = load_config(SAMPLE).model_copy(update={"root": tmp_path, "env_file": Path("keys/.env")})

    run = Run(config, None)

    assert run.env_file == REPOSITORY / "keys" / ".env"


def test_no_checkout_an_agent_reads_holds_the_critic_or_the_judge_prompt(tmp_path: Path) -> None:
    checkout = tmp_path / "checkout"
    shutil.copytree(REPOSITORY / SKILL, checkout / SKILL)  # the skill, its gates and the pipeline
    identity = ["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
    for command in (["init", "-q"], ["add", "."], ["commit", "-q", "-m", "skill"]):
        subprocess.run(["git", "-C", str(checkout), *identity, *command], check=True)
    pack = Run(load_config(SAMPLE).model_copy(update={"root": tmp_path}), ["kimi-d"]).packs[0]

    clone_without(checkout, pack.run.main, f"{SKILL}/pipeline")
    pack.setup()

    folders = (pack.run.main, pack.repo, pack.tools)
    history = [
        subprocess.run(
            ["git", "-C", str(folder), "log", "--all", "--format=", "--name-only"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for folder in (pack.run.main, pack.repo)
    ]
    readable = {path.name for folder in folders for path in folder.rglob("*")}
    readable |= {Path(line).name for log in history for line in log.split()}
    assert {"SKILL.md", "stage3.py"} <= readable
    assert not {"CRITIC_PROMPT.md", "JUDGE_PROMPT.md"} & readable


def test_an_agent_that_never_reaches_its_model_stops_its_pack(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "claude"  # Claude Code with an expired sign-in, as it answered in a pipeline run
    fake.write_text(
        '#!/bin/sh\necho \'{"type":"result","is_error":true,"total_cost_usd":0,"session_id":"s",'
        '"result":"Failed to authenticate"}\'\nexit 1\n',
    )
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setattr(agents, "POLL_SECONDS", 0)
    agent = Agent(harness="claude", model="m", budget=1)

    with pytest.raises(RuntimeError, match="at no cost"):
        run_agent(agent, "go", tmp_path / "cwd", tmp_path / "sessions", "gen")

    assert not (tmp_path / "sessions" / "gen.exit").exists()  # a resumed run starts the step again
