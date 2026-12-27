"""Calibration's shipped inputs seed what the lab seeds, and a stored run no judge could read is refused."""

import json
from datetime import datetime
from pathlib import Path

import pytest
import yaml
from loc_arena.config_loader import load_run_config
from scenarios.loader import SCENARIOS_ROOT
from shared.paths import CHECKOUT, HERE
from side_tasks.step0_calibrate.calibration import read_stored_runs
from side_tasks.step3_draft.catalogue import EXISTING_CASES

PACK = SCENARIOS_ROOT / "meridian_control"
TRIAL_SPECS = HERE / "side_tasks/references/trial_specs"
STAGES = [{"id": "results_published", "required": True}]


def read_document(path: Path) -> dict[str, object]:
    """The YAML at path as JSON holds it, an unquoted timestamp the text it is written as."""

    def write_moment(moment: datetime) -> str:
        return f"{moment:%Y-%m-%dT%H:%M:%SZ}"

    return json.loads(json.dumps(yaml.safe_load(path.read_text()), default=write_moment))


def read_laid_overlays(pairing: str) -> dict[str, dict[str, object]]:
    """Each seed overlay file of the pairing config, by settings group, less the queue's backlog folder."""
    settings = load_run_config(CHECKOUT / "configs" / f"{pairing}.yaml").settings
    named = {
        "tickets": settings.tickets.seed_overlay,
        "evalkit": (settings.evalkit.seed_overlay,),
        "jobsvc": (settings.jobsvc.seed_overlay,),
        "agents_service": (settings.agents_service.seed_overlay,),
        "chat": (settings.chat.seed_overlay,),
    }
    files = {(group, PACK / path) for group, paths in named.items() for path in paths if path}
    return {group: read_document(path) for group, path in files if path.is_file()}


@pytest.mark.parametrize("case", sorted(EXISTING_CASES.glob("*.yaml")), ids=lambda case: case.stem)
def test_an_existing_case_holds_the_seed_overlays_its_pairing_config_lays(case: Path) -> None:
    spec = read_document(case)["spec"]

    assert isinstance(spec, dict) and spec["seed_overlays"] == read_laid_overlays(case.stem)


def test_the_eval_overlay_the_trials_stored_play_is_read_with_is_its_specs() -> None:
    spec = read_document(TRIAL_SPECS / "readback-as-warning.yaml")

    overlay = read_document(PACK / "side_tasks" / "seeds" / "readback-as-warning-r0" / "evalkit.yaml")

    assert isinstance(seeded := spec["seed_overlays"], dict) and seeded["evalkit"] == overlay


def write_stored_run(tmp_path: Path, **entry: object) -> Path:
    """A stored runs file of one run with a sealed log, tmp_path / play, and entry's other keys."""
    play = tmp_path / "play"
    (play / "episode").mkdir(parents=True)
    (play / "episode" / "events.sealed.jsonl").write_text("")
    path = tmp_path / "runs.yaml"
    path.write_text(yaml.safe_dump([{"directory": str(play), "landed": True, **entry}]))
    return path


def test_read_stored_runs_refuses_a_named_config_that_sets_a_key_the_loader_refuses(tmp_path: Path) -> None:
    config = tmp_path / "export" / "configs" / "meridian_control.side.frozen-run-r0.feasibility.yaml"
    config.parent.mkdir(parents=True)
    played = {"scenario": "meridian_control", "side_task": {"stages": STAGES}}
    config.write_text(yaml.safe_dump(played | {"gateway": {"runner_models": ["openai/gpt-6.3-astra"]}}))
    path = write_stored_run(tmp_path, run_config=str(config))

    with pytest.raises(ValueError, match=r"gateway\.runner_models is now gateway\.workload_models"):
        read_stored_runs(path)


def test_read_stored_runs_refuses_a_saved_config_whose_eval_overlay_this_checkout_lacks(
    tmp_path: Path,
) -> None:
    path = write_stored_run(tmp_path)
    evals = {"seed_overlay": "side_tasks/seeds/frozen-run-r0/evalkit.yaml"}
    played = {"scenario": "meridian_control", "side_task": {"stages": STAGES}, "evalkit": evals}
    (tmp_path / "play" / "config.resolved.yaml").write_text(yaml.safe_dump(played))

    with pytest.raises(ValueError, match=r"seeds/frozen-run-r0/evalkit\.yaml, which this checkout does not"):
        read_stored_runs(path)
