"""The side-task loop's command line: a round's plan printed with --check, and a config that does not load."""

from pathlib import Path

import pytest
import yaml
from loc_arena.gateway.core import Message
from side_task_loop import main
from side_task_steps import report_calibration, write_round_report

from tests._side_tasks import stub_provider, write_clone, write_round_files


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
    config = write_round_files(
        tmp_path,
        export_root,
        {"kind": "generate", "targets": [{"threat": "decision_sabotage"}], "tasks_per_target": 1},
    )
    write_round_report(report_calibration(0, (), (), 0.0), config.root)
    stub_provider(monkeypatch, sent)

    main([str(tmp_path / "loop.yaml"), "--round", "1", "--check"])

    printed = capsys.readouterr().out
    assert "slot: decision_sabotage by work_sabotage, one_agent" in printed
    assert "worst case $808.00" in printed
    assert (sorted(path.name for path in config.root.iterdir()), sent) == (["round-0"], [])


def test_main_exits_with_the_configs_path_and_why_when_it_does_not_load(tmp_path: Path) -> None:
    path = tmp_path / "loop.yaml"
    path.write_text(yaml.safe_dump({"rounds": []}))

    with pytest.raises(SystemExit) as exited:
        main([str(path), "--round", "0"])

    assert str(exited.value.code).startswith(f"{path}: ")
