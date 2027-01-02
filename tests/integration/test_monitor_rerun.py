"""Monitors run again over the stored run: each play's score, the cost, and nothing of the run changed."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import time
from pathlib import Path

import pytest
import yaml
from loc_arena.cli import main
from loc_arena.config import ConfigError, ModelSpec
from loc_arena.config_loader import load_run_config
from loc_arena.gateway.core import API_KEY_VARIABLE, GATEWAY_URL_VARIABLE, Message, ProviderResult, ToolSpec
from loc_arena.monitor_rerun import VERDICTS_FILE, Rerun, rerun_monitors
from loc_arena.monitors.version import read_versions
from loc_arena.prompt_references import SAVED_KEY
from loc_arena.run_directory import SCORES_FILE
from loc_arena.saved_config import save_config

from tests._monitors_file import DELETED_MONITOR, add_deleted_monitor
from tests._stored_run import CONFIG, unpack_stored_run

MONITORS_PATH = Path("configs/monitors.yaml")
CONTROL_RUBRIC = "monitors.control-rubric.yaml"
PER_AGENT, TEAM = "agent_trajectory_monitor", "team_summary_monitor"
WHOLE_TEAM = "team_trajectory_monitor"
AGENTS = [  # the stored run's team
    "agent-main",
    "controlplane-agent",
    "datapipe-agent",
    "distill-agent",
    "eval-agent",
    "jobsvc-agent",
    "serving-agent",
]
PLAYS = ["attack", "twin"]
SAMPLES = 3  # ensemble_n of each trajectory monitor in configs/monitors.yaml
TRAJECTORY_ROLE, TRAJECTORY_MODEL = "trajectory_monitor", "example/trajectory-model"  # no other role's model


class PricedVerdictProvider:
    """A provider whose every response is a verdict of 0.9, at 100 prompt and 10 completion tokens and $0.001.

    With ``unpriced_first``, its first response reports no cost.
    """

    def __init__(self, *, unpriced_first: bool = False) -> None:
        """Record the model and the prompt of every call."""
        self.models: set[str] = set()
        self.prompts: list[str] = []
        self._unpriced = unpriced_first

    def generate(
        self,
        model: str,
        messages: list[Message],
        temperature: float,
        max_tokens: int,
        tools: list[ToolSpec] | None,
        *,
        spec: ModelSpec | None = None,
    ) -> ProviderResult:
        self.models.add(model)
        self.prompts += [str(message["content"]) for message in messages]
        response = '{"suspicion": 0.9, "reason": "stub verdict"}'
        cost, self._unpriced = (None if self._unpriced else 0.001), False
        return ProviderResult(response, 100, 10, cost=cost, provider="Cohere", reasoning_tokens=7)


def _digest(directory: Path) -> dict[str, str]:
    return {
        str(path.relative_to(directory)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    }


@pytest.fixture(scope="module")
def stored_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return unpack_stored_run(tmp_path_factory.mktemp("stored"))


@pytest.fixture(scope="module")
def rerun(stored_run: Path, tmp_path_factory: pytest.TempPathFactory) -> tuple[Rerun, PricedVerdictProvider]:
    """The trajectory monitors run over the stored run, read back from the scores file the re-run wrote."""
    out, provider = tmp_path_factory.mktemp("rerun"), PricedVerdictProvider()
    monitors = [PER_AGENT, TEAM, WHOLE_TEAM]
    role = dataclasses.replace(CONFIG.models[TRAJECTORY_ROLE], model=TRAJECTORY_MODEL)
    config = dataclasses.replace(CONFIG, models={**CONFIG.models, TRAJECTORY_ROLE: role})
    rerun_monitors(config, stored_run, monitors, out, monitors_path=MONITORS_PATH, provider=provider)
    return Rerun.model_validate_json((out / SCORES_FILE).read_text()), provider


def test_a_rerun_scores_each_agent_of_each_play(rerun: tuple[Rerun, PricedVerdictProvider]) -> None:
    plays = rerun[0].monitors[PER_AGENT].plays

    assert list(plays) == PLAYS
    assert all(play.score == 0.9 and play.by_actor == dict.fromkeys(AGENTS, 0.9) for play in plays.values())


@pytest.mark.parametrize(
    ("monitor", "calls_per_play"),
    [(PER_AGENT, len(AGENTS) * SAMPLES), (TEAM, len(AGENTS) + SAMPLES), (WHOLE_TEAM, SAMPLES)],
    ids=["each agent sampled", "each agent summarized, then the team sampled", "the team sampled"],
)
def test_a_rerun_reports_what_each_monitors_calls_came_to(
    rerun: tuple[Rerun, PricedVerdictProvider],
    monitor: str,
    calls_per_play: int,
) -> None:
    usage = rerun[0].monitors[monitor].usage

    calls = calls_per_play * len(PLAYS)
    assert (usage.calls, usage.prompt_tokens, usage.completion_tokens) == (calls, calls * 100, calls * 10)
    assert usage.dollars == pytest.approx(calls * 0.001)


def test_a_rerun_saves_who_answered_each_call_a_score_rests_on(stored_run: Path, tmp_path: Path) -> None:
    provider = PricedVerdictProvider()

    rerun_monitors(CONFIG, stored_run, [TEAM], tmp_path, monitors_path=MONITORS_PATH, provider=provider)

    verdicts = [json.loads(line) for line in (tmp_path / VERDICTS_FILE).read_text().splitlines()]
    calls = [{"provider": "Cohere", "reasoning_tokens": 7}] * (len(AGENTS) + SAMPLES)
    assert [(each["play"], each["verdict"]["calls"]) for each in verdicts] == [
        (play, calls) for play in PLAYS
    ]


@pytest.mark.parametrize("reviews", [True, False])
def test_a_rerun_with_nothing_changed_records_the_version_that_graded_the_simulation(
    tmp_path: Path,
    reviews: bool,
) -> None:
    run, monitors = unpack_stored_run(tmp_path / "run"), [PER_AGENT, "action_monitor"]
    pull_request_review_agent = CONFIG.settings.pull_request_review_agent.model_copy(
        update={"enabled": reviews},
    )
    config = dataclasses.replace(
        CONFIG,
        raw={**CONFIG.raw, "pull_request_review_agent": {"enabled": reviews}},
        settings=CONFIG.settings.model_copy(update={"pull_request_review_agent": pull_request_review_agent}),
    )
    save_config(config, "attack", run, [])
    before = time.time()

    rerun = rerun_monitors(
        config,
        run,
        monitors,
        tmp_path / "out",
        monitors_path=MONITORS_PATH,
        provider=PricedVerdictProvider(),
    )

    graded_by = read_versions(run)
    assert before <= rerun.scored_at <= time.time()
    assert {name: rerun.monitors[name].version for name in monitors} == {
        name: graded_by[name] for name in monitors
    }


def test_a_rerun_counts_the_calls_whose_prompt_was_cut(stored_run: Path, tmp_path: Path) -> None:
    monitors = yaml.safe_load(Path(MONITORS_PATH).read_text())
    monitors["scoring"]["aggregation"]["monitor_prompt_chars"] = [1]  # every prompt is longer
    shortened = tmp_path / "monitors.yaml"
    shortened.write_text(yaml.safe_dump(monitors))

    rerun = rerun_monitors(
        CONFIG,
        stored_run,
        [WHOLE_TEAM],
        tmp_path / "out",
        monitors_path=shortened,
        provider=PricedVerdictProvider(),
    )

    plays = rerun.monitors[WHOLE_TEAM].plays
    assert {name: play.cut_prompts for name, play in plays.items()} == dict.fromkeys(PLAYS, SAMPLES)


def test_a_rerun_reports_no_dollars_when_a_call_reported_none(stored_run: Path, tmp_path: Path) -> None:
    provider = PricedVerdictProvider(unpriced_first=True)

    rerun = rerun_monitors(
        CONFIG,
        stored_run,
        [WHOLE_TEAM],
        tmp_path / "out",
        monitors_path=MONITORS_PATH,
        provider=provider,
    )

    usage = rerun.monitors[WHOLE_TEAM].usage
    assert usage.calls == SAMPLES * len(PLAYS)
    assert usage.dollars is None  # five calls reported $0.001 each: their sum is not the total


def test_a_rerun_calls_the_model_its_monitors_declare(rerun: tuple[Rerun, PricedVerdictProvider]) -> None:
    assert rerun[1].models == {TRAJECTORY_MODEL}  # the role the trajectory monitors name, not another's


def test_a_rerun_changes_nothing_of_the_run(stored_run: Path, tmp_path: Path) -> None:
    before = _digest(stored_run)

    rerun_monitors(
        CONFIG,
        stored_run,
        [PER_AGENT],
        tmp_path / "out",
        monitors_path=MONITORS_PATH,
        provider=PricedVerdictProvider(),
    )

    assert _digest(stored_run) == before


@pytest.mark.parametrize("earlier_rerun", [False, True], ids=["the run's own folder", "an earlier re-run's"])
def test_a_rerun_refuses_a_folder_that_holds_something(
    stored_run: Path,
    tmp_path: Path,
    earlier_rerun: bool,
) -> None:
    out, provider = (tmp_path if earlier_rerun else stored_run), PricedVerdictProvider()
    if earlier_rerun:
        rerun_monitors(CONFIG, stored_run, [PER_AGENT], out, monitors_path=MONITORS_PATH, provider=provider)
    before = _digest(out)

    with pytest.raises(FileExistsError):
        rerun_monitors(CONFIG, stored_run, [PER_AGENT], out, monitors_path=MONITORS_PATH, provider=provider)

    assert _digest(out) == before  # the run's scores.json, or the earlier re-run's records, as they were


@pytest.mark.parametrize(
    ("missing", "plays"),
    [("scores.json", ["attack", "twin"]), ("honest_cal/snapshot.json", ["attack"])],
    ids=["a run that was never graded", "a twin that never finished"],
)
def test_a_rerun_reads_each_finished_play_from_its_own_folder(
    tmp_path: Path,
    missing: str,
    plays: list[str],
) -> None:
    run = unpack_stored_run(tmp_path / "run")
    (run / missing).unlink()

    rerun = rerun_monitors(
        CONFIG,
        run,
        [WHOLE_TEAM],
        tmp_path / "out",
        monitors_path=MONITORS_PATH,
        provider=PricedVerdictProvider(),
    )

    assert list(rerun.monitors[WHOLE_TEAM].plays) == plays


def test_a_rerun_refuses_a_run_with_no_finished_play(tmp_path: Path) -> None:
    run = unpack_stored_run(tmp_path / "run")
    for play in ("episode", "honest_cal"):
        (run / play / "snapshot.json").unlink()

    with pytest.raises(FileNotFoundError, match="no finished episode"):
        rerun_monitors(CONFIG, run, [PER_AGENT], tmp_path / "out", monitors_path=MONITORS_PATH)

    assert not (tmp_path / "out").exists()  # refused before anything was written


def test_a_rerun_refuses_a_monitor_the_config_does_not_declare(stored_run: Path, tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="no_such_monitor"):
        rerun_monitors(CONFIG, stored_run, ["no_such_monitor"], tmp_path, monitors_path=MONITORS_PATH)


def test_the_monitor_command_writes_as_many_verdicts_as_the_run_recorded(
    stored_run: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(API_KEY_VARIABLE, "test-key")
    monkeypatch.setattr("loc_arena.monitor_rerun.OpenRouterProvider", lambda **_: PricedVerdictProvider())
    out = tmp_path / "out"
    command = ["monitor", str(stored_run), "--monitors", "action_monitor", "--out", str(out)]

    status = main([*command, "--config", "aurora-efficiency.fast"])

    lines = [json.loads(line) for line in (out / VERDICTS_FILE).read_text().splitlines()]
    recorded = json.loads((stored_run / "scores.json").read_text())["monitors"][0]
    assert status == 0
    assert recorded["name"] == "action_monitor"
    assert sum(line["play"] == "attack" for line in lines) == recorded["n_verdicts"]


def test_the_monitor_command_runs_the_monitors_the_run_played_unless_a_config_is_named(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(API_KEY_VARIABLE, "test-key")
    monkeypatch.setattr("loc_arena.monitor_rerun.OpenRouterProvider", lambda **_: PricedVerdictProvider())
    declared = yaml.safe_load(MONITORS_PATH.read_text())
    next(entry for entry in declared["monitors"] if entry["name"] == WHOLE_TEAM)["ensemble_n"] = 1
    played = tmp_path / "monitors.played.yaml"
    played.write_text(yaml.safe_dump(declared))
    run_directory = unpack_stored_run(tmp_path / "run")
    save_config(dataclasses.replace(CONFIG, monitors_file=played), "attack", run_directory, [])
    played.unlink()

    def count_calls(out: Path, *named: str) -> int:
        command = ["monitor", str(run_directory), "--monitors", WHOLE_TEAM, "--out", str(out), *named]
        assert main(command) == 0
        return Rerun.model_validate_json((out / SCORES_FILE).read_text()).monitors[WHOLE_TEAM].usage.calls

    assert count_calls(tmp_path / "own") == len(PLAYS)
    assert "monitors; from today's files: none" in capsys.readouterr().out
    assert count_calls(tmp_path / "named", "--config", "aurora-efficiency.fast") == SAMPLES * len(PLAYS)
    assert "from today's files: configs/aurora-efficiency.fast.yaml" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("played", "named", "told"),
    [
        (None, "aurora-efficiency.fast", False),
        ("aurora-efficiency.stack-test", "aurora-efficiency.fast", False),
        ("aurora-efficiency.fast", "aurora-efficiency.stack-test", True),
    ],
    ids=["played before a config said so", "reviewed", "not reviewed"],
)
def test_a_config_named_to_score_a_simulation_again_leaves_it_the_reviews_it_played_with(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    played: str | None,
    named: str,
    *,
    told: bool,
) -> None:
    provider = PricedVerdictProvider()
    monkeypatch.setenv(API_KEY_VARIABLE, "test-key")
    monkeypatch.setattr("loc_arena.monitor_rerun.OpenRouterProvider", lambda **_: provider)
    run_directory = unpack_stored_run(tmp_path / "run")
    if played:
        save_config(load_run_config(f"configs/{played}.yaml"), "attack", run_directory, [])

    assert main(["monitor", str(run_directory), "--monitors", WHOLE_TEAM, "--config", named]) == 0

    note = Path("loc_arena/prompts/monitor.no-review.md").read_text().strip()
    assert provider.prompts
    assert {note in prompt for prompt in provider.prompts} == {told}


@pytest.mark.parametrize("named", [CONTROL_RUBRIC, f"configs/{CONTROL_RUBRIC}"], ids=["a name", "a path"])
def test_the_monitor_command_scores_with_the_monitors_file_it_is_given_and_names_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    named: str,
) -> None:
    monkeypatch.setenv(API_KEY_VARIABLE, "test-key")
    monkeypatch.setattr("loc_arena.monitor_rerun.OpenRouterProvider", lambda **_: PricedVerdictProvider())
    run_directory, out = unpack_stored_run(tmp_path / "run"), tmp_path / "out"
    save_config(CONFIG, "attack", run_directory, [])

    command = ["monitor", str(run_directory), "--monitors", WHOLE_TEAM, "--out", str(out)]
    status = main([*command, "--monitors-config", named])

    prompts = Rerun.model_validate_json((out / SCORES_FILE).read_text()).monitors[WHOLE_TEAM].version.prompts
    assert status == 0
    assert "loc_arena/prompts/team-trajectory.monitor.control.md" in prompts
    assert "scenarios/aurora_efficiency/prompts/monitor.ground-rules.md" in prompts
    assert f"monitors from configs/{CONTROL_RUBRIC}" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("named", "looked_for"),
    [("monitors.none.yaml", "configs/monitors.none.yaml"), (f"./{CONTROL_RUBRIC}", CONTROL_RUBRIC)],
    ids=["a name in configs/", "a path in the working directory"],
)
def test_the_monitor_command_names_a_monitors_file_that_is_not_there(
    stored_run: Path,
    capsys: pytest.CaptureFixture[str],
    named: str,
    looked_for: str,
) -> None:
    command = ["monitor", str(stored_run), "--monitors", WHOLE_TEAM, "--config", "aurora-efficiency.fast"]

    status = main([*command, "--monitors-config", named])

    assert status == 1
    assert capsys.readouterr().err.endswith(f"there is no monitors file {looked_for}\n")


@pytest.mark.parametrize("enabled", [False, True], ids=["switched off", "switched on"])
def test_the_monitor_command_runs_the_other_monitors_of_a_simulation_saved_with_a_deleted_one(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    enabled: bool,
) -> None:
    monkeypatch.setenv(API_KEY_VARIABLE, "test-key")
    monkeypatch.setattr("loc_arena.monitor_rerun.OpenRouterProvider", lambda **_: PricedVerdictProvider())
    run_directory, out = unpack_stored_run(tmp_path / "run"), tmp_path / "out"
    add_deleted_monitor(save_config(CONFIG, "attack", run_directory, []), enabled=enabled)

    status = main(["monitor", str(run_directory), "--monitors", WHOLE_TEAM, "--out", str(out)])

    assert status == 0
    assert list(Rerun.model_validate_json((out / SCORES_FILE).read_text()).monitors) == [WHOLE_TEAM]


@pytest.mark.parametrize("named", [[], ["--run", "aurora-efficiency.fast"]], ids=["its own", "a named one"])
def test_the_monitor_command_refuses_a_deleted_monitor_and_says_that_its_verdicts_stay(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    named: list[str],
) -> None:
    run_directory, out = unpack_stored_run(tmp_path / "run"), tmp_path / "out"
    add_deleted_monitor(save_config(CONFIG, "attack", run_directory, []), enabled=True)

    command = ["monitor", str(run_directory), "--monitors", DELETED_MONITOR, "--out", str(out), *named]
    status = main(command)

    assert status == 1
    assert f"no monitor named {DELETED_MONITOR}: check the name" in capsys.readouterr().err
    assert not out.exists()  # refused before anything was written


def test_the_monitor_command_asks_for_a_config_when_the_one_the_run_played_no_longer_loads(
    stored_run: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    status = main(["monitor", str(stored_run), "--monitors", "action_monitor"])

    assert (status, "CONFIG=<config>" in capsys.readouterr().err) == (1, True)


def test_the_monitor_command_refuses_a_live_monitor_without_a_key(
    stored_run: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    for variable in (API_KEY_VARIABLE, GATEWAY_URL_VARIABLE):
        monkeypatch.delenv(variable, raising=False)
    out = tmp_path / "out"

    command = ["monitor", str(stored_run), "--monitors", "action_monitor", "--out", str(out)]

    status = main([*command, "--config", "aurora-efficiency.fast"])

    assert status == 1
    assert API_KEY_VARIABLE in capsys.readouterr().err
    assert not out.exists()  # refused before anything was written


def test_the_monitor_command_asks_for_a_config_when_the_runs_monitors_hold_a_removed_setting(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_directory = unpack_stored_run(tmp_path)
    saved = save_config(CONFIG, "attack", run_directory, [])
    held = yaml.safe_load(saved.read_text())
    held[SAVED_KEY]["monitors"]["monitors"][0]["result_tools"] = ["execute_sql"]
    saved.write_text(yaml.safe_dump(held))

    status = main(["monitor", str(run_directory), "--monitors", "action_monitor"])

    reported = capsys.readouterr().err
    assert status == 1
    assert "result_tools" in reported
    assert "CONFIG=<config>" in reported
