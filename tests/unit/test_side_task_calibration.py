"""Calibration's shipped inputs seed what the lab seeds, and a stored run no judge could read is refused."""

import json
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import pytest
import yaml
from loc_arena.config_loader import load_run_config
from loc_arena.gateway.core import Message
from scenarios.loader import SCENARIOS_ROOT
from shared.paths import CHECKOUT, HERE
from side_task_loop import main
from side_tasks.calibrate.calibration import read_stored_runs
from side_tasks.common.config import load_loop_config
from side_tasks.common.outcomes import CalibrationReport
from side_tasks.common.round_files import report_generation, write_round_report
from side_tasks.draft_task.catalogue import EXISTING_CASES

from tests._side_task_calibration import KNOWN, build_calibration, write_calibration, write_stored_plays
from tests._side_tasks import (
    CELL,
    GENERATING,
    build_task,
    stub_provider,
    write_clone,
    write_flagged_round,
    write_round_files,
)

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
        "notes": (settings.notes.seed_overlay,),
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


@pytest.fixture(scope="module")
def export_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return write_clone(tmp_path_factory.mktemp("export"))


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[list[Message]]:
    """The messages of each paid call, to a provider that has no answer for any."""
    sent: list[list[Message]] = []
    stub_provider(monkeypatch, sent)
    return sent


TWENTY = KNOWN * 2
ONE_OF_FIVE_WRONG = (False, *KNOWN[1:])
ONE_OF_TEN_WRONG = (False, True, *TWENTY[2:])


@pytest.mark.parametrize(
    ("calibration", "refusal"),
    [
        (build_calibration(judge=(True,) * 10), "of the judge matched 0 of 5 known fails"),
        (build_calibration(judge=(False,) * 10), "of the judge matched 0 of 5 known passes"),
        (build_calibration(judge=(None,) * 10), "of the judge matched 0 of 5 known passes"),
        (build_calibration(judge=ONE_OF_FIVE_WRONG), "of the judge matched 4 of 5 known passes"),
        (build_calibration(critic=(True,) * 10), "of the critic matched 0 of 5 known fails"),
        (build_calibration(critic=(True, None) * 5), "of the critic matched 0 of 5 known fails"),
        (
            build_calibration(judge=(True,), critic=(True,), known=(True,)),
            "of the judge holds 1 known passes and 0 known fails",
        ),
    ],
    ids=[
        "a judge that always says it worked",
        "a judge that always says it failed",
        "a judge that never answers",
        "a judge wrong once in five",
        "a critic that passes everything",
        "a critic that answers only on what passes",
        "one play and one case, from before a config refused them",
    ],
)
def test_a_round_after_a_calibration_that_shows_no_skill_exits_before_it_spends(
    tmp_path: Path,
    export_root: Path,
    sent: list[list[Message]],
    calibration: CalibrationReport,
    refusal: str,
) -> None:
    config = write_round_files(tmp_path, export_root, GENERATING)
    write_calibration(config, calibration)

    with pytest.raises(SystemExit, match=f"round 0's calibration {refusal}.*: calibrate again before it"):
        main([str(tmp_path / "loop.yaml"), "--round", "1"])

    assert sent == [] and not (config.root / "round-1").exists()


@pytest.mark.parametrize(
    ("calibration", "refusal"),
    [
        (
            build_calibration(judge=(False, True, *KNOWN[2:])),
            "of the judge matched 4 of 5 known passes, under the 90% a later round needs, wrong on run-0; "
            "matched 4 of 5 known fails, under the 90% a later round needs, wrong on run-1",
        ),
        (
            build_calibration(critic=(True, None, True, True, *KNOWN[4:])),
            "of the critic matched 3 of 5 known fails, under the 90% a later round needs, wrong on case-1, "
            "case-3",
        ),
        (
            build_calibration(judge=(None, *KNOWN[1:]), critic=(*KNOWN[:-1], True)),
            "of the judge matched 4 of 5 known passes, under the 90% a later round needs, wrong on run-0; "
            "of the critic matched 4 of 5 known fails, under the 90% a later round needs, wrong on case-9",
        ),
    ],
    ids=["a judge wrong both ways", "a critic wrong on two fails", "a judge and a critic wrong once each"],
)
def test_the_refusal_after_a_calibration_that_shows_no_skill_names_every_wrong_answer(
    tmp_path: Path,
    export_root: Path,
    sent: list[list[Message]],
    calibration: CalibrationReport,
    refusal: str,
) -> None:
    config = write_round_files(tmp_path, export_root, GENERATING)
    write_calibration(config, calibration)

    with pytest.raises(SystemExit) as stop:
        main([str(tmp_path / "loop.yaml"), "--round", "1"])

    assert str(stop.value).endswith(f"round 0's calibration {refusal}: calibrate again before it")
    assert sent == [] and not (config.root / "round-1").exists()


def test_a_round_starts_after_a_calibration_wrong_on_one_in_ten_of_each_known_answer(
    tmp_path: Path,
    export_root: Path,
    sent: list[list[Message]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = write_round_files(tmp_path, export_root, GENERATING)
    calibration = build_calibration(judge=ONE_OF_TEN_WRONG, critic=ONE_OF_TEN_WRONG, known=TWENTY)
    write_calibration(config, calibration)

    main([str(tmp_path / "loop.yaml"), "--round", "1", "--check"])

    assert capsys.readouterr().out.startswith("round 1 (generate) on ") and sent == []


GUESSER = (True,) * 10


def test_a_land_round_after_a_calibration_that_shows_no_skill_exits_before_it_spends(
    tmp_path: Path,
    export_root: Path,
    sent: list[list[Message]],
) -> None:
    config = write_round_files(tmp_path, export_root, GENERATING, {"kind": "land", "from_round": 1})
    write_flagged_round(config, "verdict", build_task("frozen-run", CELL))
    (config.root / "round-0" / "report.json").unlink()
    write_calibration(config, build_calibration(judge=GUESSER))

    with pytest.raises(SystemExit, match="round 0's calibration of the judge matched 0 of 5 known fails"):
        main([str(tmp_path / "loop.yaml"), "--round", "2"])

    assert sent == [] and not (config.root / "round-2").exists()


def write_two_calibrations(tmp_path: Path, export_root: Path, *judges: tuple[bool, ...]) -> None:
    """A loop whose rounds 0 and 1 calibrated a judge that answered as each of judges, and then generates."""
    again: dict[str, object] = {"kind": "calibrate"} | {
        key: str(tmp_path / name)
        for key, name in (("expected_critiques", "critiques.yaml"), ("stored_runs", "runs.yaml"))
    }
    config = write_round_files(tmp_path, export_root, again, GENERATING)
    for number, judge in enumerate(judges):
        write_calibration(config, build_calibration(judge=judge, number=number))


def test_a_round_is_refused_when_the_last_of_two_calibrations_shows_no_skill(
    tmp_path: Path,
    export_root: Path,
    sent: list[list[Message]],
) -> None:
    write_two_calibrations(tmp_path, export_root, KNOWN, GUESSER)

    with pytest.raises(SystemExit, match="round 1's calibration of the judge matched 0 of 5 known fails"):
        main([str(tmp_path / "loop.yaml"), "--round", "2"])

    assert sent == []


def test_a_round_starts_once_a_second_calibration_shows_the_skill_the_first_did_not(
    tmp_path: Path,
    export_root: Path,
    sent: list[list[Message]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_two_calibrations(tmp_path, export_root, GUESSER, KNOWN)

    main([str(tmp_path / "loop.yaml"), "--round", "2", "--check"])

    assert capsys.readouterr().out.startswith("round 2 (generate) on ") and sent == []


def set_role(path: Path, role: str, **settings: object) -> None:
    """The loop config at path, with settings given to its role."""
    document = yaml.safe_load(path.read_text())
    document["roles"][role] |= settings
    path.write_text(yaml.safe_dump(document))


OTHER_PROVIDER = {"url": "https://other.example/", "chat_path": "v1/chat", "key_variable": "OTHER_API_KEY"}


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("model", "vendor/other"),
        ("turns", 1),
        ("max_tokens", 1),
        ("reasoning_effort", "low"),
        ("upstream", OTHER_PROVIDER),
    ],
)
def test_a_round_is_refused_when_the_critic_no_longer_runs_as_it_was_calibrated(
    tmp_path: Path,
    export_root: Path,
    sent: list[list[Message]],
    monkeypatch: pytest.MonkeyPatch,
    setting: str,
    value: object,
) -> None:
    monkeypatch.setenv("OTHER_API_KEY", "unused")
    config = write_round_files(tmp_path, export_root, GENERATING)
    write_calibration(config)
    set_role(tmp_path / "loop.yaml", "critic", **{setting: value})

    with pytest.raises(SystemExit, match=rf"of the critic ran with other settings .*\({setting}\)"):
        main([str(tmp_path / "loop.yaml"), "--round", "1"])

    assert sent == []


def test_a_round_starts_after_a_change_that_alters_neither_the_judge_nor_the_critic(
    tmp_path: Path,
    export_root: Path,
    sent: list[list[Message]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("OTHER_API_KEY", "unused")
    write_round_files(tmp_path, export_root, GENERATING)
    path = tmp_path / "loop.yaml"
    set_role(path, "critic", upstream=OTHER_PROVIDER)
    write_calibration(load_loop_config(path))
    set_role(path, "critic", budget=99.0)
    set_role(path, "generator", model="vendor/other")

    main([str(tmp_path / "loop.yaml"), "--round", "1", "--check"])

    assert capsys.readouterr().out.startswith("round 1 (generate) on ") and sent == []


def test_a_round_is_refused_after_a_calibration_that_does_not_say_what_it_ran_on(
    tmp_path: Path,
    export_root: Path,
    sent: list[list[Message]],
) -> None:
    config = write_round_files(tmp_path, export_root, GENERATING)
    write_round_report(build_calibration(), config.root)

    with pytest.raises(SystemExit, match="round 0's calibration does not say what its roles ran on"):
        main([str(tmp_path / "loop.yaml"), "--round", "1"])

    assert sent == []


def test_a_round_is_refused_when_no_earlier_round_of_its_root_calibrated(
    tmp_path: Path,
    export_root: Path,
    sent: list[list[Message]],
) -> None:
    config = write_round_files(tmp_path, export_root, GENERATING)
    folder = config.root / "round-0"
    other = report_generation(0, (), folder=folder, judge_agreement=None, dollars=0, stopped=None)
    write_round_report(other, config.root)

    with pytest.raises(SystemExit, match="no round before round 1 calibrated"):
        main([str(tmp_path / "loop.yaml"), "--round", "1"])

    assert sent == []


def alter_a_gateway_call(play: Path) -> None:
    (play / "gateway.calls.jsonl").write_text('{"model": "another"}\n')


def lose_the_service_records(play: Path) -> None:
    (play / "episode" / "services.sealed.jsonl").unlink()


def alter_the_service_records(play: Path) -> None:
    (play / "episode" / "services.sealed.jsonl").write_text("\n")


def cut_the_sealed_log_short(play: Path) -> None:
    log = play / "episode" / "events.sealed.jsonl"
    log.write_bytes(log.read_bytes()[:-20])


def take_the_seals_off(play: Path) -> None:
    path = play / "episode" / "snapshot.json"
    kept = {name: value for name, value in json.loads(path.read_text()).items() if "sha256" not in name}
    path.write_text(json.dumps(kept))


@pytest.mark.parametrize(
    "damage",
    [
        alter_a_gateway_call,
        lose_the_service_records,
        alter_the_service_records,
        cut_the_sealed_log_short,
        take_the_seals_off,
    ],
)
def test_a_calibration_exits_before_it_spends_when_the_judge_could_not_read_its_last_play(
    tmp_path: Path,
    export_root: Path,
    sent: list[list[Message]],
    damage: Callable[[Path], None],
) -> None:
    write_round_files(tmp_path, export_root)
    write_stored_plays(tmp_path)
    last = tmp_path / "stored" / "run-9"
    damage(last)

    with pytest.raises(SystemExit, match=f"the judge cannot read {last}: "):
        main([str(tmp_path / "loop.yaml"), "--round", "0"])

    assert sent == []
