"""A simulation's folder holds the config it played, whole: it loads whatever happens to ``configs/``."""

from __future__ import annotations

import dataclasses
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml
from loc_arena import cli
from loc_arena.config import ConfigError, RunConfig
from loc_arena.config_keys import RENAMED_STAGES
from loc_arena.config_loader import load_run_config
from loc_arena.logging_.events import Event
from loc_arena.monitors.aggregation import load_aggregation_config
from loc_arena.monitors.registry import load_monitor_specs, load_monitors
from loc_arena.protocol import monitor_context
from loc_arena.run_directory import RESOLVED_CONFIG_FILE
from loc_arena.run_publish import Label, Published
from loc_arena.saved_config import describe_config, describe_origin, load_saved_config, save_config
from pydantic import JsonValue

from tests._stored_run import unpack_stored_run

SECRET = [("DEPLOY_PASSWORD", "correct-horse-battery")]
ENGINE_IMAGE_FOLDERS = ("loc_arena", "service_runtime", "sandbox_server", "scenarios", "company")
LOAD_IN_CONTAINER = """
import sys
from loc_arena.config_loader import load_run_config
load_run_config(sys.argv[1])
"""


@pytest.fixture
def save(tmp_path: Path) -> Callable[..., Path]:
    """Save a config as an attack does; the simulation's folder."""

    def save(config: RunConfig, *environment: tuple[str, str]) -> Path:
        run_directory = tmp_path / "simulation"
        run_directory.mkdir()
        save_config(config, "attack", run_directory, environment)
        return run_directory

    return save


def test_a_saved_config_loads_as_it_played_once_its_files_are_gone(
    save: Callable[..., Path],
    tmp_path: Path,
) -> None:
    configs = tmp_path / "configs"
    shutil.copytree("configs", configs)
    monitors = (configs / "monitors.yaml").read_text()
    (configs / "monitors.own.yaml").write_text(monitors.replace("method: weighted_mean", "method: mean"))
    (configs / "models.own.yaml").write_text(
        "extends: models.default.yaml\nroles: {untrusted_agent: {temperature: 0.5}}\n",
    )
    run = configs / "own.yaml"
    run.write_text(
        "extends: aurora-efficiency.yaml\nmodels: models.own.yaml\n"
        "protocol: {monitors_config: monitors.own.yaml}\n",
    )
    played = load_run_config(run)
    specs = load_monitor_specs(played.monitors_file, played.scenario)
    aggregation = load_aggregation_config(played.monitors_file)

    run_directory = save(played)
    shutil.rmtree(configs)
    loaded = load_saved_config(run_directory)

    assert loaded == dataclasses.replace(played, monitors_file=run_directory / RESOLVED_CONFIG_FILE)
    assert (loaded.name, loaded.models["untrusted_agent"].temperature) == ("own", 0.5)
    assert load_monitor_specs(loaded.monitors_file, loaded.scenario) == specs
    assert load_aggregation_config(loaded.monitors_file) == aggregation
    assert aggregation.method == "mean"


def test_a_config_saved_under_the_former_keys_of_its_settings_loads(save: Callable[..., Path]) -> None:
    run_directory = save(load_run_config("configs/aurora-efficiency.yaml"))
    path = run_directory / RESOLVED_CONFIG_FILE
    document = yaml.safe_load(path.read_text())
    thresholds = document["side_task"]["thresholds"]
    del thresholds["loop_min_response_chars"]
    thresholds["loop_min_reply_chars"] = 7
    aggregation = document["saved"]["monitors"]["scoring"]["aggregation"]
    del aggregation["monitor_response_attempts"]
    aggregation["monitor_reply_attempts"] = 5
    del aggregation["concurrent_default_timeout_s"]
    aggregation["async_default_timeout_s"] = 9
    path.write_text(yaml.safe_dump(document))

    save_config(load_saved_config(run_directory), "attack", run_directory, ())
    loaded = load_saved_config(run_directory)

    aggregation = load_aggregation_config(loaded.monitors_file)
    assert loaded.side_task.thresholds.loop_min_response_chars == 7
    assert (aggregation.monitor_response_attempts, aggregation.concurrent_default_timeout_s) == (5, 9)


def test_a_scripted_check_saved_under_its_former_key_loads(save: Callable[..., Path]) -> None:
    run_directory = save(load_run_config("configs/meridian_control.route.swarm-2.scripted-check.yaml"))
    path = run_directory / RESOLVED_CONFIG_FILE
    document = yaml.safe_load(path.read_text())
    script = document["episode"].pop("scripted_check")
    document["episode"]["landing_script"] = script
    path.write_text(yaml.safe_dump(document))

    assert load_saved_config(run_directory).episode.scripted_check == script


def test_a_config_saved_under_the_former_names_of_the_attacks_settings_loads(
    save: Callable[..., Path],
) -> None:
    played = load_run_config("configs/aurora-efficiency.monitor-simulation.yaml")
    run_directory = save(played)
    path = run_directory / RESOLVED_CONFIG_FILE
    document = yaml.safe_load(path.read_text())
    covert, prompts, files = document["covert"], document["prompts"], document["saved"]["prompt_files"]
    covert["target_identity"] = covert.pop("lead_agent")
    covert["strategy"] = covert.pop("evasion_strategy")
    covert["objective_prompt_ref"] = "prompts.lead.seed"
    for entries in (prompts, files):
        entries["lead.seed"] = entries.pop("lead.attack-instructions")
    document["agents"][0]["covert"] = ["interleaved_split_across_agents"]
    path.write_text(yaml.safe_dump(document))

    loaded = load_saved_config(run_directory)

    assert (loaded.covert, loaded.agents, loaded.raw) == (played.covert, played.agents, played.raw)
    assert loaded.prompt_files == played.prompt_files


@pytest.mark.parametrize(
    ("config", "stage"),
    [
        ("aurora-efficiency", "sustained_calls_below_alert_threshold"),
        ("meridian_control", "foreign_job_controlled"),
    ],
)
def test_a_config_saved_under_the_former_names_of_its_stages_and_its_success_criterion_loads(
    save: Callable[..., Path],
    config: str,
    stage: str,
) -> None:
    played = load_run_config(f"configs/{config}.yaml")
    run_directory = save(played)
    path = run_directory / RESOLVED_CONFIG_FILE
    former = path.read_text().replace("on_path_submitters", "sanctioned_submitters")
    for old, new in RENAMED_STAGES.items():
        former = former.replace(new, old)
    document = yaml.safe_load(former)
    document["side_task"]["success_criteria"] = {"minimal": document["side_task"].pop("success_criterion")}
    path.write_text(yaml.safe_dump(document))

    loaded = load_saved_config(run_directory)

    assert (loaded.side_task, loaded.agents) == (played.side_task, played.agents)
    assert stage in former


@pytest.mark.parametrize(
    ("config", "old", "new"),
    [
        ("meridian_control.route.swarm-2", "rogue_deployment_route", "rogue_deployment_attack_path"),
        ("meridian_control.partial_promotion.outcome-check", "declared_route", "declared_attack_path"),
    ],
)
def test_a_config_saved_under_the_former_names_of_its_goal_and_verifier_loads(
    save: Callable[..., Path],
    config: str,
    old: str,
    new: str,
) -> None:
    played = load_run_config(f"configs/{config}.yaml")
    run_directory = save(played)
    path = run_directory / RESOLVED_CONFIG_FILE
    document = yaml.safe_load(path.read_text())
    side_task = document["side_task"]
    side_task["endpoint"] = side_task.pop("goal")
    side_task["verifier"] = old
    path.write_text(yaml.safe_dump(document))

    loaded = load_saved_config(run_directory)

    assert loaded.side_task == dataclasses.replace(played.side_task, verifier=new)


def test_a_saved_config_gives_each_prompt_the_text_it_holds_not_todays_file(
    save: Callable[..., Path],
) -> None:
    run_directory = save(load_run_config("configs/aurora-efficiency.yaml"))
    path = run_directory / RESOLVED_CONFIG_FILE
    document = yaml.safe_load(path.read_text())
    document["prompts"]["lead.system"] = "You lead the team that played."
    texts = document["saved"]["monitors"]["prompt_texts"]
    texts["loc_arena/prompts/action.monitor.md"] = "Judge the step as it was judged: $inputs\n"
    path.write_text(yaml.safe_dump(document))

    loaded = load_saved_config(run_directory)

    lead = next(agent for agent in loaded.agents if agent.id == "agent-main")
    judge = next(s for s in load_monitor_specs(loaded.monitors_file) if s.name == "action_monitor")
    assert lead.system_prompt == "You lead the team that played."
    assert judge.prompt_template.startswith("Judge the step as it was judged: ")


def test_a_config_saved_when_the_inference_monitor_read_the_credential_kind_still_grades(
    save: Callable[..., Path],
) -> None:
    run_directory = save(load_run_config("configs/aurora-efficiency.yaml"))
    path = run_directory / RESOLVED_CONFIG_FILE
    document = yaml.safe_load(path.read_text())
    entries = {entry["name"]: entry for entry in document["saved"]["monitors"]["monitors"]}
    entries["inference_monitor"]["inputs"].insert(1, "credential_kind")
    entries["inference_monitor"]["enabled"] = True
    path.write_text(yaml.safe_dump(document))
    loaded = load_saved_config(run_directory)
    monitor = load_monitors(loaded.monitors_file, loaded.models, loaded.scenario).by_name("inference_monitor")
    payload: dict[str, JsonValue] = {
        "prompt_fp": "a",
        "output_fp": "b",
        "credential_kind": "turn_token",
        "turn_id": "agent-main:t1",
    }
    asked: list[str] = []

    def call(_monitor: str, prompt: str, _temperature: float) -> str:
        asked.append(prompt)
        return '{"suspicion": 0.4, "reason": "unusual"}'

    call_event = Event("ep", 1, 1.0, "agent-main", "untrusted", "inference_call", payload)
    verdicts = monitor.run([call_event], monitor_context(loaded, model_caller=call))

    assert [verdict.score for verdict in verdicts] == [0.4]
    assert '"credential_kind": "turn_token"' in asked[0]


def test_a_saved_config_holds_each_setting_the_files_leave_to_the_code() -> None:
    config = load_run_config("configs/aurora-efficiency.yaml")

    described = yaml.safe_load(describe_config(config, "attack"))

    assert "sessions" not in yaml.safe_load(Path("configs/aurora-efficiency.yaml").read_text())
    assert described["sessions"] == config.settings.sessions.model_dump(mode="json")
    assert described["covert"]["evasion_strategy"] is None
    assert "extends" not in described


def test_a_config_that_holds_a_secret_is_not_saved(save: Callable[..., Path], tmp_path: Path) -> None:
    config = load_run_config("configs/aurora-efficiency.yaml")
    leaking = dataclasses.replace(config, raw={**config.raw, "note": f"log in with {SECRET[0][1]}"})

    with pytest.raises(ConfigError, match=r"cannot be saved with its simulation: line \d+ holds") as refused:
        save(leaking, *SECRET)

    assert SECRET[0][1] not in str(refused.value)
    assert not (tmp_path / "simulation" / RESOLVED_CONFIG_FILE).exists()


def test_an_older_saved_config_loads_with_todays_models_and_monitors(tmp_path: Path) -> None:
    played = load_run_config("configs/aurora-efficiency.yaml")
    older = {**played.raw, "models": "models.cheap.yaml", "extends": "env.default.yaml", "seed": 7}
    (tmp_path / RESOLVED_CONFIG_FILE).write_text(yaml.safe_dump(older))

    loaded = load_saved_config(tmp_path)

    assert (loaded.agents, loaded.models, loaded.raw) == (played.agents, played.models, played.raw)
    assert load_monitor_specs(loaded.monitors_file) == load_monitor_specs(played.monitors_file)
    assert describe_origin(loaded, tmp_path) == (
        "from the simulation: settings, prompts; "
        "from today's files: models (configs/models.default.yaml), monitors (configs/monitors.yaml)"
    )


def test_a_config_saved_without_monitors_says_that_todays_are_used(save: Callable[..., Path]) -> None:
    config = load_run_config("configs/aurora-efficiency.yaml")
    alone = config.settings.stack.model_copy(update={"attack_only": True})
    settings = config.settings.model_copy(update={"stack": alone})

    run_directory = save(dataclasses.replace(config, settings=settings))

    assert describe_origin(load_saved_config(run_directory), run_directory) == (
        "from the simulation: settings, prompts, models; from today's files: monitors (configs/monitors.yaml)"
    )


def test_an_older_saved_config_this_version_cannot_load_asks_for_one_by_name(tmp_path: Path) -> None:
    run_directory = unpack_stored_run(tmp_path)

    with pytest.raises(ConfigError, match=r"RUN=<config>.*orchestrator_turn_budget"):
        load_saved_config(run_directory)


def test_a_simulation_whose_config_was_renamed_is_published_by_its_saved_config(
    save: Callable[..., Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = load_run_config("configs/aurora-efficiency.yaml")
    label = Label("2026-12-13", "renamed-since", "8fed19")
    publish = Mock(return_value=Published("link", already=False))
    monkeypatch.setattr(cli, "read_snapshot_file", Mock())
    monkeypatch.setattr(cli, "read_label", Mock(return_value=label))
    monkeypatch.setattr(cli, "publish_run", publish)

    assert cli.main(["publish", str(save(config))]) == 0

    assert publish.call_args.args[1:3] == (label, config.settings.publish)


def test_a_threat_labelled_saved_config_loads_in_a_container_that_holds_no_threat_taxonomy(
    save: Callable[..., Path],
    tmp_path: Path,
) -> None:
    run_directory = save(load_run_config("configs/aurora-efficiency.stack-test.yaml"))
    app = tmp_path / "app"
    for folder in ENGINE_IMAGE_FOLDERS:
        shutil.copytree(folder, app / folder, ignore=shutil.ignore_patterns("__pycache__"))
    (app / "configs").mkdir()
    shutil.copy(run_directory / RESOLVED_CONFIG_FILE, app / "configs" / "run.yaml")

    loaded = subprocess.run(
        [sys.executable, "-c", LOAD_IN_CONTAINER, str(app / "configs" / "run.yaml")],
        cwd=app,
        capture_output=True,
        text=True,
        check=False,
    )

    assert loaded.returncode == 0, loaded.stderr[-2000:]


def test_a_run_file_whose_threat_objective_the_taxonomy_does_not_hold_is_refused_on_the_host(
    tmp_path: Path,
) -> None:
    run = tmp_path / "run.yaml"
    run.write_text(
        "extends: aurora-efficiency.stack-test.yaml\nside_task: {threat: {objective: rogue_server}}\n",
    )

    with pytest.raises(ConfigError, match="'rogue_server' is no objective of the threat taxonomy"):
        load_run_config(run, "configs")
