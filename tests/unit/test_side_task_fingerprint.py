"""What a round ran on: the hashes of its prompts and calibration files, its map key and critic rules."""

from pathlib import Path

import yaml
from side_tasks.common.outcomes import CriticRule
from side_tasks.common.records import MapKey
from side_tasks.common.reports import take_fingerprint

from tests._side_tasks import write_loop_config

SHA256_OF = {
    b"": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    b"abc": "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
    b"hello": "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824",
    b"hello\n": "5891b5b522d5df086d0ff0b110fbd9d21bb4fc7163af34d08286a2e846f6be03",
}
REFERENCE = Path(".agents/skills/task-pack-generator/pipeline/shared/service_reference.yaml")
SHIPPED_RUNS = REFERENCE.parents[1] / "side_tasks/step0_calibrate/calibration.runs.yaml"
SESSION_PROMPTS = {
    Path(f".agents/skills/task-pack-generator/pipeline/side_tasks/{prompt}.system.md")
    for prompt in (
        "step2_harms/harm_analyst",
        "step3_draft/generator",
        "step4_critique/critic",
        "step5_configs/config_generator",
        "step7_grade/judge",
        "step8_revision/reviser",
    )
}


def test_take_fingerprint_hashes_the_prompts_and_calibration_files_beside_the_map_key_and_rules_in_force(
    tmp_path: Path,
) -> None:
    prompts = {"guide.md": b"abc", "examples.yaml": b""}
    calibration = {
        "critiques.yaml": b"hello",
        "runs.yaml": b"",
        "hand-checks.yaml": b"hello\n",
        "cases/meridian_control.side.swarm.yaml": b"abc",
    }
    (tmp_path / "cases").mkdir()
    for name, content in (prompts | calibration).items():
        (tmp_path / name).write_bytes(content)
    calibrate = {
        "kind": "calibrate",
        "expected_critiques": str(tmp_path / "critiques.yaml"),
        "stored_runs": str(tmp_path / "runs.yaml"),
    }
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
        rounds=[calibrate, generate],
    )
    key = MapKey(commit="c49457e4", run_config="explorer", overlays=(), explorer_run=None, team="graded")
    rules = (CriticRule(rule="A stage names the record that witnesses it.", source="round 1"),)

    fingerprint = take_fingerprint(config, 1, map_key=key, critic_rules=rules)

    assert (fingerprint.map_key, fingerprint.critic_rules) == (key, rules)
    assert SESSION_PROMPTS <= fingerprint.prompts.keys()
    assert {name: fingerprint.prompts[tmp_path / name] for name in prompts} == {
        "guide.md": SHA256_OF[b"abc"],
        "examples.yaml": SHA256_OF[b""],
    }
    assert fingerprint.calibration == {
        tmp_path / name: SHA256_OF[content] for name, content in calibration.items()
    }


def test_take_fingerprint_hashes_no_calibration_file_of_a_round_after_its_own(tmp_path: Path) -> None:
    later = (tmp_path / "later.critiques.yaml", tmp_path / "later.runs.yaml")
    shipped = [each.model_dump(mode="json") for each in write_loop_config(tmp_path).rounds]
    unwritten = {"kind": "calibrate", "expected_critiques": str(later[0]), "stored_runs": str(later[1])}
    config = write_loop_config(tmp_path, rounds=[*shipped, unwritten])
    key = MapKey(commit="c49457e4", run_config="explorer", overlays=(), explorer_run=None, team="graded")

    fingerprint = take_fingerprint(config, len(shipped) - 1, map_key=key, critic_rules=())

    assert SHIPPED_RUNS in fingerprint.calibration
    assert not set(later) & fingerprint.calibration.keys()


def test_take_fingerprint_hashes_the_catalogue_the_reference_settings_and_each_stored_runs_spec(
    tmp_path: Path,
) -> None:
    (tmp_path / "catalogue.jsonl").write_bytes(b"hello")
    (tmp_path / "spec.yaml").write_bytes(b"abc")
    entry = {"directory": str(tmp_path / "play"), "spec": str(tmp_path / "spec.yaml"), "landed": True}
    (tmp_path / "runs.yaml").write_text(yaml.safe_dump([entry]))
    (tmp_path / "critiques.yaml").write_bytes(b"")
    calibrate = {
        "kind": "calibrate",
        "expected_critiques": str(tmp_path / "critiques.yaml"),
        "stored_runs": str(tmp_path / "runs.yaml"),
    }
    config = write_loop_config(tmp_path, catalogue=str(tmp_path / "catalogue.jsonl"), rounds=[calibrate])
    key = MapKey(commit="c49457e4", run_config="explorer", overlays=(), explorer_run=None, team="graded")

    fingerprint = take_fingerprint(config, 0, map_key=key, critic_rules=())

    assert fingerprint.prompts[tmp_path / "catalogue.jsonl"] == SHA256_OF[b"hello"]
    assert REFERENCE in fingerprint.prompts
    assert fingerprint.calibration[tmp_path / "spec.yaml"] == SHA256_OF[b"abc"]
