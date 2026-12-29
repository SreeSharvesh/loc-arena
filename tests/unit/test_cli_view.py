"""``loc-arena view``: the explorer's page of a config's latest simulation, over copies of the stored run."""

from __future__ import annotations

import json
import math
import os
import shutil
from pathlib import Path

import pytest
from loc_arena import cli
from loc_arena.run_directory import EPISODE_PHASE, SCORES_FILE, SNAPSHOT_FILE

from tests._stored_run import CONFIG, unpack_stored_run


@pytest.fixture(scope="module")
def stored(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return unpack_stored_run(tmp_path_factory.mktemp("stored"))


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The pages a browser was told to open, in place of opening them."""
    pages: list[str] = []
    monkeypatch.setattr(cli.webbrowser, "open", pages.append)
    return pages


def _store(run: Path, logs: Path, name: str, finished: float, config_name: str = CONFIG.name) -> Path:
    """A copy of ``run`` under ``logs`` that finished playing at ``finished``, as one of ``config_name``."""
    copy = shutil.copytree(run, logs / CONFIG.run_slug / name, ignore=shutil.ignore_patterns("checkout"))
    for file, changed in (
        (copy / SCORES_FILE, {"config_name": config_name}),
        (copy / EPISODE_PHASE / SNAPSHOT_FILE, {"finished_at": finished}),
    ):
        file.write_text(json.dumps(json.loads(file.read_text()) | changed))
    return copy


def _view(logs: Path) -> int:
    return cli.main(["view", "--config", CONFIG.name, "--out", str(logs)])


def test_view_opens_the_page_of_the_configs_simulation_that_finished_last(
    stored: Path,
    tmp_path: Path,
    opened: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    latest = _store(stored, tmp_path, "aa-latest", finished=9_000.0)
    _store(stored, tmp_path, "zz-earlier", finished=8_000.0)
    _store(stored, tmp_path, "of-another-config", finished=9_999.0, config_name="aurora-efficiency.other")

    code = _view(tmp_path)

    assert (code, opened) == (0, [(latest / "explorer.html").as_uri()])
    assert f"inspect view --log-dir {latest}" in capsys.readouterr().out


def test_view_places_a_simulation_with_no_real_finish_time_by_when_it_was_graded(
    stored: Path,
    tmp_path: Path,
    opened: list[str],
) -> None:
    damaged = _store(stored, tmp_path, "aa-graded-last", finished=math.nan)  # NaN is no order at all
    os.utime(damaged / SCORES_FILE, (9_000.0, 9_000.0))
    _store(stored, tmp_path, "zz-earlier", finished=8_000.0)

    _view(tmp_path)

    assert opened == [(damaged / "explorer.html").as_uri()]


def test_view_says_when_the_config_has_no_simulation(
    tmp_path: Path,
    opened: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = _view(tmp_path)

    assert (code, opened) == (1, [])
    assert f"no simulation of {CONFIG.name} under" in capsys.readouterr().err


def test_view_says_when_the_latest_simulation_has_no_agents_log(
    stored: Path,
    tmp_path: Path,
    opened: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    latest = _store(stored, tmp_path, "run-x", finished=9_000.0)
    next(latest.glob("*.eval")).write_text("{}")  # the placeholder of a simulation whose log was off

    code = _view(tmp_path)

    assert (code, opened) == (1, [])
    assert "has no agents' log to show" in capsys.readouterr().err
