"""A simulation's folder holds the config it played, whole: it loads whatever happens to ``configs/``."""

from __future__ import annotations

import dataclasses
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml
from loc_arena import saved_config
from loc_arena.config import ConfigError, RunConfig, load_run_config
from loc_arena.monitors.aggregation import load_aggregation_config
from loc_arena.monitors.registry import load_monitor_specs
from loc_arena.run_directory import RESOLVED_CONFIG_FILE, RUN_FILE
from loc_arena.run_identity import RunIdentity
from loc_arena.saved_config import describe_config, load_saved_config, read_played_engine, save_config

from tests._stored_run import unpack_stored_run
from tests.unit._engine_checkout import commit_engine

SECRET = [("DEPLOY_PASSWORD", "correct-horse-battery")]


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The engine's checkout, with one commit."""
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    commit_engine(checkout)
    monkeypatch.setattr(saved_config, "REPOSITORY", checkout)
    return checkout


@pytest.fixture
def save(checkout: Path, tmp_path: Path) -> Callable[..., Path]:
    """Save a config as an attack does, on that checkout; the simulation's folder."""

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
        "extends: models.cheap.yaml\nroles: {untrusted_agent: {temperature: 0.5}}\n",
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


def test_a_saved_config_holds_each_setting_the_files_leave_to_the_code() -> None:
    config = load_run_config("configs/aurora-efficiency.yaml")

    described = yaml.safe_load(describe_config(config, "attack"))

    assert "sessions" not in yaml.safe_load(Path("configs/aurora-efficiency.yaml").read_text())
    assert described["sessions"] == config.settings.sessions.model_dump(mode="json")
    assert described["covert"]["strategy"] is None
    assert "extends" not in described


def test_a_saved_config_names_the_code_it_ran_on_and_how_the_checkout_differed(
    save: Callable[..., Path],
    checkout: Path,
) -> None:
    (checkout / "engine.py").write_text("LIMIT = 2\n")
    (checkout / "new.py").write_text(f"NEW = True\nPASSWORD = '{SECRET[0][1]}'\n")

    engine = read_played_engine(save(load_run_config("configs/aurora-efficiency.yaml"), *SECRET))

    assert engine is not None
    assert engine.modified
    assert "-LIMIT = 1\n+LIMIT = 2\n" in engine.diff
    assert "+NEW = True\n+<withheld: " in engine.diff
    assert SECRET[0][1] not in engine.diff


def test_a_config_that_holds_a_secret_is_not_saved(save: Callable[..., Path], tmp_path: Path) -> None:
    config = load_run_config("configs/aurora-efficiency.yaml")
    leaking = dataclasses.replace(config, raw={**config.raw, "note": f"log in with {SECRET[0][1]}"})

    with pytest.raises(ConfigError, match=r"cannot be saved with its simulation: line \d+ holds") as refused:
        save(leaking, *SECRET)

    assert SECRET[0][1] not in str(refused.value)
    assert not (tmp_path / "simulation" / RESOLVED_CONFIG_FILE).exists()


def test_an_older_saved_config_loads_with_todays_models_and_monitors(tmp_path: Path) -> None:
    played = load_run_config("configs/aurora-efficiency.yaml")
    older = {**played.raw, "extends": "env.default.yaml", "seed": 7}
    (tmp_path / RESOLVED_CONFIG_FILE).write_text(yaml.safe_dump(older))
    (tmp_path / RUN_FILE).write_text('{"commit": "abc", "modified": false}')

    loaded = load_saved_config(tmp_path)

    assert (loaded.agents, loaded.models, loaded.raw) == (played.agents, played.models, played.raw)
    assert load_monitor_specs(loaded.monitors_file) == load_monitor_specs(played.monitors_file)
    assert read_played_engine(tmp_path) == RunIdentity(commit="abc", modified=False)


def test_an_older_saved_config_this_version_cannot_load_asks_for_one_by_name(tmp_path: Path) -> None:
    run_directory = unpack_stored_run(tmp_path)

    with pytest.raises(ConfigError, match=r"RUN=<config>.*orchestrator_turn_budget"):
        load_saved_config(run_directory)
