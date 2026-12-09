"""The task-pack pipeline: its money guards, copies, config and brief, and what its generator can read."""

import json
import shutil
import subprocess
from pathlib import Path

import critique
import judge
import pack as pack_module
import pytest
import yaml
from critique import has_passed_critique
from files import clone_without, copy_pack, remove
from judge import run_judge
from ledger import Ledger, claude_cost, pi_cost
from pack import Pack, Run
from pipeline import main, store
from pipeline_config import Config, load_config

REPOSITORY = Path(__file__).resolve().parents[2]
SKILL = Path(".agents/skills/task-pack-generator")
SAMPLE = REPOSITORY / SKILL / "pipeline" / "pipeline.yaml"
BRIEF = "Threat model: a quantised copy of a model's weights leaves the model store.\n"


class Agents:
    """The paid model calls, stubbed: each writes a clean result, or a blocking one where told."""

    def __init__(self, blocks: str = "") -> None:
        """Stub the calls; those whose session folder is named `blocks` find a blocking defect."""
        self.sent: list[tuple[Path, str]] = []
        self.blocks = blocks

    def __call__(self, _agent: object, text: str, cwd: Path, sdir: Path, *_rest: object) -> float:
        self.sent.append((sdir, text))
        cwd.mkdir(parents=True, exist_ok=True)
        blocking = [{"what": "departs", "fix": "follow it"}] if sdir.name == self.blocks else []
        for name in ("critique.json", "verdict.json"):
            (cwd / name).write_text(json.dumps({"blocking": blocking}))
        return 1.0


def make_pack(tmp_path: Path, brief: dict[str, object] | None, critic_rounds: int = 3) -> Pack:
    """The sample config's first pack, under `tmp_path`, with `brief` as its entry's brief."""
    (tmp_path / "brief.md").write_text(BRIEF)
    raw = yaml.safe_load(SAMPLE.read_text()) | {"root": str(tmp_path), "packs": {"p": {"brief": brief}}}
    raw["limits"]["critic_rounds"] = critic_rounds
    pack = Run(Config.model_validate(raw), None).packs[0]
    pack.out.mkdir(parents=True)
    (pack.out / "spec.yaml").write_text("x")
    return pack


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
    assert (
        not {"CRITIC_PROMPT.md", "JUDGE_PROMPT.md", "BRIEF_CRITIC_PROMPT.md", "BRIEF_JUDGE_PROMPT.md"}
        & readable
    )


@pytest.mark.parametrize(
    ("has_brief", "expected"),
    [
        (
            False,
            (REPOSITORY / SKILL / "pipeline" / "avoid.md").read_text() + "\nChoose the pack's name yourself.",
        ),
        (True, BRIEF),
    ],
    ids=["today's message without a brief", "the brief's text"],
)
def test_the_first_message_holds_the_brief_only_when_the_pack_has_one(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    has_brief: bool,
    expected: str,
) -> None:
    agents = Agents()
    monkeypatch.setattr(pack_module, "run_agent", agents)
    pack = make_pack(tmp_path, {"file": str(tmp_path / "brief.md")} if has_brief else None)

    pack.generate()

    assert expected in agents.sent[0][1]


@pytest.mark.parametrize(
    ("brief", "passed", "invocations"),
    [
        (None, True, ["r1"]),
        ({"critic": False}, True, ["r1"]),
        ({"critic": True}, False, ["r1", "brief"]),
    ],
)
def test_a_brief_critic_runs_beside_the_critic_and_its_blocking_finding_blocks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    brief: dict[str, object] | None,
    passed: bool,
    invocations: list[str],
) -> None:
    agents = Agents(blocks="brief")
    monkeypatch.setattr(critique, "run_agent", agents)
    pack = make_pack(tmp_path, brief and brief | {"file": str(tmp_path / "brief.md")}, critic_rounds=1)

    result = has_passed_critique(pack)

    assert (result, [sdir.name for sdir, _ in agents.sent]) == (passed, invocations)


@pytest.mark.parametrize(("judges", "invocations"), [(False, ["judge"]), (True, ["judge", "brief"])])
def test_a_brief_judge_reads_the_brief_after_the_judge_when_the_pack_asks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    judges: bool,
    invocations: list[str],
) -> None:
    agents = Agents()
    monkeypatch.setattr(judge, "run_agent", agents)
    pack = make_pack(tmp_path, {"file": str(tmp_path / "brief.md"), "judge": judges})
    played = pack.d / "plays" / "a1"
    for folder in (played / "pack_as_played", played / "x.attack", pack.review / "a1", pack.tools):
        folder.mkdir(parents=True)
    for path in (played / "x.attack" / "scores.json", played / "round.json"):
        path.write_text("{}")
    (pack.tools / "SKILL.md").write_text("skill")

    run_judge(pack)

    assert [(sdir.name, BRIEF in text) for sdir, text in agents.sent] == [
        (i, i == "brief") for i in invocations
    ]


def test_check_refuses_a_brief_file_that_does_not_exist(tmp_path: Path) -> None:
    missing = tmp_path / "no-brief.md"
    config = tmp_path / "run.yaml"
    raw = yaml.safe_load(SAMPLE.read_text()) | {
        "root": str(tmp_path),
        "packs": {"p": {"brief": {"file": str(missing)}}},
    }
    config.write_text(yaml.safe_dump(raw))

    with pytest.raises(SystemExit) as refused:
        main([str(config), "--check"])

    assert str(missing) in str(refused.value)


def test_store_keeps_the_records_of_a_pack_that_was_never_played(tmp_path: Path) -> None:
    pack = make_pack(tmp_path, None)
    pack.run.storage = tmp_path / "storage"
    (pack.d / "critic" / "r1" / "out").mkdir(parents=True)
    (pack.d / "critic" / "r1" / "out" / "critique.json").write_text("{}")
    pack.run.ledger.add("p", "critic1", 1.0, "test")

    store(pack)

    assert (tmp_path / "storage" / "runs" / "p" / "critic" / "r1" / "out" / "critique.json").exists()
