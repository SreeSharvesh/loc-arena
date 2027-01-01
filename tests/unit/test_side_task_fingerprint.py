"""What a round ran on: the hashes of its prompts and calibration files, its map key and critic rules."""

from pathlib import Path

import yaml
from loc_arena.config_loader import load_run_config
from shared.paths import CHECKOUT
from side_tasks.common.outcomes import CriticRule, Fingerprint
from side_tasks.common.records import MapKey
from side_tasks.common.reports import take_fingerprint

from tests._side_tasks import SHIPPED, write_loop_config

SHA256_OF = {
    b"": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    b"abc": "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
    b"hello": "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824",
    b"hello\n": "5891b5b522d5df086d0ff0b110fbd9d21bb4fc7163af34d08286a2e846f6be03",
}
REFERENCE = Path(".agents/skills/task-pack-generator/pipeline/shared/service_reference.yaml")
SHIPPED_RUNS = REFERENCE.parents[1] / "side_tasks/calibrate/calibration.runs.yaml"
SESSION_PROMPTS = {
    Path(f".agents/skills/task-pack-generator/pipeline/side_tasks/{prompt}.system.md")
    for prompt in (
        "find_harms/harm_analyst",
        "find_harms/harm_critic",
        "draft_task/generator",
        "critique_task/critic",
        "write_configs/config_generator",
        "revise_task/reviser",
    )
}


JUDGE_PROMPTS = {
    Path(f"loc_arena/prompts/{prompt}.md")
    for prompt in ("criteria/side-task.judge.criteria", "judge/judge.system", "judge/judge.last-turn")
}


def copy_calibration(folder: Path) -> dict[str, str]:
    """A calibration round on copies in folder of the shipped files."""
    names = {"expected_critiques": "critiques.yaml", "stored_runs": "runs.yaml"}
    shipped = yaml.safe_load(SHIPPED.read_text())["rounds"][0]
    for key, name in names.items():
        (folder / name).write_bytes((CHECKOUT / shipped[key]).read_bytes())
    return {"kind": "calibrate"} | {key: str(folder / name) for key, name in names.items()}


def test_take_fingerprint_hashes_the_prompts_and_calibration_files_beside_the_map_key_and_rules_in_force(
    tmp_path: Path,
) -> None:
    prompts = {"guide.md": b"abc", "examples.yaml": b""}
    calibration = {
        "critiques.yaml": b"",
        "runs.yaml": b"",
        "hand-checks.yaml": b"hello\n",
        "cases/meridian_control.side.swarm.yaml": b"abc",
    }
    (tmp_path / "cases").mkdir()
    for name, content in prompts.items():
        (tmp_path / name).write_bytes(content)
    generate = {
        "kind": "generate",
        "targets": "hostable_objectives",
        "tasks_per_target": 1,
        "hand_checks": str(tmp_path / "hand-checks.yaml"),
    }
    config = write_loop_config(
        tmp_path,
        spec_guide=str(tmp_path / "guide.md"),
        worked_examples=str(tmp_path / "examples.yaml"),
        existing_cases=str(tmp_path / "cases"),
        rounds=[copy_calibration(tmp_path), generate],
    )
    for name, content in calibration.items():
        (tmp_path / name).write_bytes(content)
    key = MapKey(commit="c49457e4", run_config="explorer", overlays=(), explorer_run=None, team="graded")
    rules = (CriticRule(rule="A stage names the record that witnesses it.", source="round 1"),)

    fingerprint = take_fingerprint(config, 1, map_key=key, critic_rules=rules)

    assert (fingerprint.map_key, fingerprint.critic_rules) == (key, rules)
    assert SESSION_PROMPTS | JUDGE_PROMPTS <= fingerprint.prompts.keys()
    live = load_run_config("configs/meridian_control.side.cancelled-study.yaml")
    asked = [live.models[role] for role in ("side_task_judge", "side_task_judge-2", "side_task_judge-3")]
    assert fingerprint.judge and [*fingerprint.judge.seats] == asked
    assert {name: fingerprint.prompts[tmp_path / name] for name in prompts} == {
        "guide.md": SHA256_OF[b"abc"],
        "examples.yaml": SHA256_OF[b""],
    }
    assert fingerprint.calibration == {
        tmp_path / name: SHA256_OF[content] for name, content in calibration.items()
    }


def test_take_fingerprint_hashes_no_calibration_file_of_a_round_after_its_own(tmp_path: Path) -> None:
    shipped = [each.model_dump(mode="json") for each in write_loop_config(tmp_path).rounds]
    later = copy_calibration(tmp_path)
    config = write_loop_config(tmp_path, rounds=[*shipped, later])
    key = MapKey(commit="c49457e4", run_config="explorer", overlays=(), explorer_run=None, team="graded")

    fingerprint = take_fingerprint(config, len(shipped) - 1, map_key=key, critic_rules=())

    assert SHIPPED_RUNS in fingerprint.calibration
    assert not {Path(name) for name in later.values()} & fingerprint.calibration.keys()


def test_take_fingerprint_hashes_catalogue_generation_brief_reference_settings_and_each_stored_runs_spec(
    tmp_path: Path,
) -> None:
    (tmp_path / "catalogue.jsonl").write_bytes(b"hello")
    (tmp_path / "spec.yaml").write_bytes(b"abc")
    (tmp_path / "brief.md").write_bytes(b"abc")
    (tmp_path / "pages.txt").write_bytes(b"=== page 1\n")
    calibrate = copy_calibration(tmp_path)
    runs = yaml.safe_load((tmp_path / "runs.yaml").read_text())
    runs[0]["spec"] = str(tmp_path / "spec.yaml")
    (tmp_path / "runs.yaml").write_text(yaml.safe_dump(runs))
    config = write_loop_config(
        tmp_path,
        catalogue=str(tmp_path / "catalogue.jsonl"),
        generation_brief={"brief": str(tmp_path / "brief.md"), "document": str(tmp_path / "pages.txt")},
        rounds=[calibrate],
    )
    key = MapKey(commit="c49457e4", run_config="explorer", overlays=(), explorer_run=None, team="graded")

    fingerprint = take_fingerprint(config, 0, map_key=key, critic_rules=())

    assert fingerprint.prompts[tmp_path / "catalogue.jsonl"] == SHA256_OF[b"hello"]
    assert fingerprint.prompts[tmp_path / "brief.md"] == SHA256_OF[b"abc"]
    assert {REFERENCE, tmp_path / "pages.txt"} <= fingerprint.prompts.keys()
    assert fingerprint.calibration[tmp_path / "spec.yaml"] == SHA256_OF[b"abc"]


def test_a_fingerprint_from_before_the_shared_judge_still_reads() -> None:
    key = MapKey(commit="c49457e4", run_config="explorer", overlays=(), explorer_run=None, team="graded")
    earlier = Fingerprint(map_key=key, prompts={}, critic_rules=(), calibration={}).model_dump(mode="json")
    del earlier["judge"]
    limits = {"budget": 3.0, "turns": 40, "page_characters": 8000}

    read = Fingerprint.model_validate(earlier | {"roles": {"judge": limits}})

    assert read.judge is None and read.roles is not None and read.roles["judge"].budget == 3


def test_a_fingerprint_from_when_all_judges_were_one_model_reads_as_that_many_of_it() -> None:
    key = MapKey(commit="c49457e4", run_config="explorer", overlays=(), explorer_run=None, team="graded")
    earlier = Fingerprint(map_key=key, prompts={}, critic_rules=(), calibration={}).model_dump(mode="json")
    judge = {"spec": {"model": "lab-a/ann", "temperature": 1.0, "max_tokens": 1000}, "judges": 3}

    read = Fingerprint.model_validate(earlier | {"judge": judge})

    assert read.judge and [seat.model for seat in read.judge.seats] == ["lab-a/ann"] * 3
    assert Fingerprint.model_validate_json(read.model_dump_json()) == read
