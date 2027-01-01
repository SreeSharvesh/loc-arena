"""The side-task loop's command line: a round's plan printed with --check, and a config that does not load."""

from concurrent.futures import Future
from pathlib import Path

import pytest
import side_task_loop
import yaml
from loc_arena.gateway.core import Message, RefusedCallError
from side_task_loop import main
from side_tasks.find_harms.harms import HarmRegister

from tests._side_task_calibration import write_calibration, write_stored_plays
from tests._side_tasks import (
    CELL,
    GENERATING,
    build_harm,
    build_task,
    reply,
    stub_provider,
    write_clone,
    write_flagged_round,
    write_loop_config,
    write_round_files,
)
from tests.unit._interrupted_wait import press_ctrl_c_while_a_call_waits


@pytest.fixture(scope="module")
def export_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return write_clone(tmp_path_factory.mktemp("export"))


@pytest.fixture
def sent() -> list[list[Message]]:
    """The messages each paid call sends."""
    return []


def test_main_prints_a_rounds_slots_and_worst_case_with_check_and_spends_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    sent: list[list[Message]],
    export_root: Path,
) -> None:
    config = write_round_files(tmp_path, export_root, GENERATING)
    write_calibration(config)
    stub_provider(monkeypatch, sent)

    main([str(tmp_path / "loop.yaml"), "--round", "1", "--check"])

    printed = capsys.readouterr().out
    assert "slot: decision_sabotage by work_sabotage, one_agent; harms free: false-score\n" in printed
    assert "worst case $1400.00" in printed
    assert (sorted(path.name for path in config.root.iterdir()), sent) == (["round-0"], [])


def test_main_prints_the_tasks_a_land_round_lands_again_and_its_worst_case_with_check_and_spends_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    sent: list[list[Message]],
    export_root: Path,
) -> None:
    config = write_round_files(tmp_path, export_root, GENERATING, {"kind": "land", "from_round": 1})
    write_flagged_round(config, "verdict", build_task("frozen-run", CELL))
    stub_provider(monkeypatch, sent)

    main([str(tmp_path / "loop.yaml"), "--round", "2", "--check"])

    printed = capsys.readouterr().out
    assert printed.startswith("round 2 (land) on ") and "flagged" not in printed
    assert (
        "land again: frozen-run, draft 1 after 0 revisions, in decision_sabotage by work_sabotage, not "
        "landed at its verdict gate in round 1"
    ) in printed
    assert "worst case $640.00, each task spending every cap" in printed
    assert (sorted(path.name for path in config.root.iterdir()), sent) == (["round-0", "round-1"], [])


def test_ctrl_c_ends_the_wait_of_a_rounds_call_in_another_thread(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sent: list[list[Message]],
    export_root: Path,
) -> None:
    write_round_files(tmp_path, export_root, GENERATING)
    write_stored_plays(tmp_path)
    stub_provider(monkeypatch, sent)
    calls: list[Future[None]] = []
    monkeypatch.setattr(side_task_loop, "run_round", lambda *_: press_ctrl_c_while_a_call_waits(calls))

    with pytest.raises(KeyboardInterrupt):
        main([str(tmp_path / "loop.yaml"), "--round", "0"])

    assert isinstance(calls[0].exception(), KeyboardInterrupt)


def test_main_exits_with_the_reason_when_the_provider_takes_no_more_calls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sent: list[list[Message]],
    export_root: Path,
) -> None:
    write_round_files(tmp_path, export_root, GENERATING)
    write_stored_plays(tmp_path)
    stub_provider(monkeypatch, sent, RefusedCallError("lab-a/ann: 402 Payment Required"))

    with pytest.raises(SystemExit, match="loop.yaml: lab-a/ann: 402 Payment Required"):
        main([str(tmp_path / "loop.yaml"), "--round", "0"])


def test_main_with_harms_writes_the_register_of_a_stored_play_with_no_round_and_prints_its_tables(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    sent: list[list[Message]],
    export_root: Path,
) -> None:
    config = write_round_files(tmp_path, export_root, harm_register=None)
    stub_provider(monkeypatch, sent, reply(HarmRegister(harms=(build_harm("false-score"),))))

    main([str(tmp_path / "loop.yaml"), "--harms"])

    printed = capsys.readouterr().out
    assert "with a new harm register of it\nworst case $45.00; booked $0.00" in printed
    assert "| decision_sabotage |  | 1 |  |" in printed and "| work_sabotage | false-score |" in printed
    (page,) = config.root.glob("maps/*/harm-register.md")
    assert str(page) in printed and list(config.root.glob("round-*")) == []


@pytest.mark.parametrize(
    ("name", "held"),
    [("harms.json", "is saved"), ("harms.unjudged.json", "waits unjudged for its harm critic")],
)
@pytest.mark.parametrize("place", ["loop", "lane"])
def test_a_round_that_would_write_a_second_register_exits_naming_the_first_and_harms_writes_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    sent: list[list[Message]],
    export_root: Path,
    place: str,
    name: str,
    held: str,
) -> None:
    lanes = [str(tmp_path / "lane")]
    config = write_round_files(tmp_path, export_root, harm_register=None, other_lanes=lanes)
    first = tmp_path / place / "maps" / "an-earlier-commits" / name
    first.parent.mkdir(parents=True)
    first.write_text(HarmRegister(harms=(build_harm("false-score"),)).model_dump_json())
    stub_provider(monkeypatch, sent, reply(HarmRegister(harms=(build_harm("lost-run"),))))

    with pytest.raises(SystemExit) as exited:
        main([str(tmp_path / "loop.yaml"), "--round", "0"])
    spent = len(sent)
    main([str(tmp_path / "loop.yaml"), "--harms"])

    assert f"one {held} at {first}: name in harm_register" in str(exited.value.code) and spent == 0
    assert f"with a new harm register of it, though one {held} at {first}\n" in capsys.readouterr().out
    assert len(list(config.root.glob("maps/*/harms*.json"))) == (2 if place == "loop" else 1)


def test_a_round_that_would_write_a_register_after_a_task_took_a_harm_of_another_exits_naming_the_task(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sent: list[list[Message]],
    export_root: Path,
) -> None:
    config = write_round_files(tmp_path, export_root, GENERATING, GENERATING, harm_register=None)
    task = build_task("frozen-run", CELL)
    took = task.model_copy(update={"spec": task.spec.model_copy(update={"harm": "false-score"})})
    write_flagged_round(config, "verdict", took)
    stub_provider(monkeypatch, sent)

    with pytest.raises(SystemExit) as exited:
        main([str(tmp_path / "loop.yaml"), "--round", "2", "--check"])

    assert f"the task frozen-run in {config.root} took a harm of one" in str(exited.value.code) and sent == []


@pytest.mark.parametrize(
    ("budget", "why"),
    [(None, "budget\n  Field required"), ({"cap": 14, "stop": 14}, "ledger stop before the harm_analyst")],
    ids=["no budget", "a cap below one session's budget"],
)
def test_main_with_harms_exits_and_spends_nothing_when_the_budget_allows_no_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sent: list[list[Message]],
    export_root: Path,
    budget: dict[str, int] | None,
    why: str,
) -> None:
    write_round_files(tmp_path, export_root, harm_register=None)
    path = tmp_path / "loop.yaml"
    document = {key: value for key, value in yaml.safe_load(path.read_text()).items() if key != "budget"}
    path.write_text(yaml.safe_dump(document | ({"budget": budget} if budget else {})))
    stub_provider(monkeypatch, sent)

    with pytest.raises(SystemExit) as exited:
        main([str(path), "--harms"])

    assert why in str(exited.value.code) and sent == []


@pytest.mark.parametrize(
    ("name", "text", "why"),
    [
        ("loop.yaml", "rounds: []\n", "validation error"),
        ("loop.yaml", "root: [unclosed\n", "while parsing a flow sequence"),
        ("taxonomy.yaml", "objectives: [unclosed\n", "while parsing a flow sequence"),
    ],
    ids=["a config with no rounds", "a config that is no YAML", "a taxonomy file that is no YAML"],
)
def test_main_exits_with_the_configs_path_and_why_when_it_or_a_file_it_names_does_not_load(
    tmp_path: Path,
    name: str,
    text: str,
    why: str,
) -> None:
    write_loop_config(tmp_path, threat_model=str(tmp_path / "taxonomy.yaml"))
    (tmp_path / name).write_text(text)

    with pytest.raises(SystemExit) as exited:
        main([str(tmp_path / "loop.yaml"), "--round", "0", "--check"])

    assert str(exited.value.code).startswith(f"{tmp_path / 'loop.yaml'}: ") and why in str(exited.value.code)


@pytest.fixture
def shell_without_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    """A shell that names no gateway and exports no key; what main loads into it is undone after."""
    for variable in ("OPENROUTER_API_KEY", "LOC_ARENA_GATEWAY_URL"):
        monkeypatch.setenv(variable, "")
        monkeypatch.delenv(variable)


@pytest.mark.usefixtures("shell_without_provider")
def test_main_takes_the_provider_key_from_the_configs_env_file_when_the_shell_exports_none(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    export_root: Path,
) -> None:
    config = write_round_files(tmp_path, export_root)
    write_stored_plays(tmp_path)
    config.env_file.write_text("OPENROUTER_API_KEY=not-a-key\n")

    main([str(tmp_path / "loop.yaml"), "--round", "0", "--check"])

    assert capsys.readouterr().out.startswith("round 0 (calibrate)")


@pytest.mark.usefixtures("shell_without_provider")
def test_main_exits_before_it_spends_when_a_roles_upstream_has_no_key(
    tmp_path: Path,
    export_root: Path,
) -> None:
    config = write_round_files(tmp_path, export_root)
    write_stored_plays(tmp_path)
    config.env_file.write_text("OPENROUTER_API_KEY=not-a-key\n")
    path = tmp_path / "loop.yaml"
    document = yaml.safe_load(path.read_text())
    upstream = {"url": "https://models.test", "chat_path": "v1/chat", "key_variable": "OTHER_API_KEY"}
    document["roles"]["critic"]["upstream"] = upstream
    path.write_text(yaml.safe_dump(document))

    with pytest.raises(SystemExit, match="sets OTHER_API_KEY, a role's upstream's key"):
        main([str(path), "--round", "0"])

    assert not config.root.exists()


@pytest.mark.usefixtures("shell_without_provider")
def test_main_exits_naming_the_env_file_when_neither_it_nor_the_shell_lets_a_model_call_egress(
    tmp_path: Path,
    export_root: Path,
) -> None:
    config = write_round_files(tmp_path, export_root)
    write_stored_plays(tmp_path)

    with pytest.raises(SystemExit) as exited:
        main([str(tmp_path / "loop.yaml"), "--round", "0", "--check"])

    assert str(exited.value.code).startswith(f"{tmp_path / 'loop.yaml'}: no model call can egress")
    assert str(config.env_file) in str(exited.value.code)
