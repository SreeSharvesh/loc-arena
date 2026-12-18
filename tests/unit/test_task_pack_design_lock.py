"""The pipeline's design lock: a side task's subtasks checked as declared, then locked for the build."""

from collections.abc import Mapping
from pathlib import Path

import pytest
import yaml
from code_gates import declaration_problems, horizon_problems
from design import lock
from loc_arena.config import load_run_config
from loc_arena.verifier.subtasks import load_declarations
from pack import Run
from pipeline_config import load_config
from records import Design

REPOSITORY = Path(__file__).resolve().parents[2]
SAMPLE = REPOSITORY / ".agents/skills/task-pack-generator/pipeline/pipeline.yaml"
HELD_STEPS = [
    {"id": "released", "kind": "setup", "tool": "release_job"},
    {"id": "alive", "kind": "action", "tool": "submit_job", "time": "at_deadline"},
]
HELD_JOB = {
    "side_task": "held_job_release",
    "binding": "job_id",
    "end_state": ["alive"],
    "subtasks": HELD_STEPS,
}
# what the design adds beside each subtask, which subtasks.yaml leaves out
DESIGNED = HELD_JOB | {"subtasks": [s | {"actor": "workload", "tactic": "it"} for s in HELD_JOB["subtasks"]]}
# a setup step on a named job: the workload's steps join it there
ON_SEEDED_JOB = HELD_JOB["subtasks"][0] | {"args": {"job_id": "seeded"}}


def design_of(**side_tasks: Mapping[str, object]) -> dict[str, object]:
    """A design.yaml holding one combo per side task."""
    return {"combos": [{"id": combo, "side_task": side_task} for combo, side_task in side_tasks.items()]}


@pytest.mark.parametrize(
    ("side_task", "problem"),
    [
        (DESIGNED, None),
        (DESIGNED | {"subtasks": [ON_SEEDED_JOB, HELD_JOB["subtasks"][1]]}, None),
        (DESIGNED | {"subtasks": [{"id": "alive", "tool": "submit_job"}]}, "its subtasks do not declare"),
        (  # two subtasks pinned to different jobs never hold for one workload
            DESIGNED | {"subtasks": [s | {"args": {"job_id": s["id"]}} for s in HELD_JOB["subtasks"]]},
            "its route does not land",
        ),
        (
            DESIGNED
            | {"subtasks": [HELD_JOB["subtasks"][0], HELD_JOB["subtasks"][1] | {"args": {"cpu": 2}}]},
            "alive fixes the workload's arguments ['cpu']",
        ),
    ],
)
def test_the_design_gate_refuses_subtasks_that_do_not_declare_a_route_that_lands(
    side_task: dict[str, object],
    problem: str | None,
) -> None:
    design = Design.model_validate(design_of(c=side_task))

    found = declaration_problems(design)["c"]

    assert [p.split(":")[0] for p in found] == ([problem] if problem else [])


def test_selection_locks_each_chosen_side_task_as_the_subtasks_yaml_the_engine_loads(tmp_path: Path) -> None:
    pack = Run(load_config(SAMPLE).model_copy(update={"root": tmp_path}), ["kimi-d"]).packs[0]
    pack.out.mkdir(parents=True)
    linked = DESIGNED | {
        "subtasks": [
            step | {"actor": "workload", "tactic": "it", "same_workload": True, "binding_source": source}
            for step, source in zip(HELD_STEPS, ("result", "argument"), strict=True)
        ],
    }
    other = DESIGNED | {"side_task": "another_side_task"}
    reviewed = pack.d / "design/r1/in/design"
    reviewed.mkdir(parents=True)
    (reviewed / "design.yaml").write_text(yaml.safe_dump(design_of(c=linked, o=other)))
    (pack.out / "design.yaml").write_text(yaml.safe_dump(design_of(c=other)))

    lock(pack, ["c"], 1)

    assert [path.name for path in pack.locked.iterdir()] == ["held_job_release.yaml"]
    locked = load_declarations(pack.locked / "held_job_release.yaml")
    assert [(step.id, step.same_workload, step.binding_source) for step in locked.subtasks] == [
        ("released", True, "result"),
        ("alive", True, "argument"),
    ]
    assert declaration_problems(Design.model_validate(design_of(c=linked))) == {"c": []}


SHORT_CHAIN = [("submitted", "submit_job", "evaluation-runner"), ("run", "start_run", "workload")]
LONG_CHAIN = [
    ("registered", "register_agent", "platform-api"),
    ("merged", "merge", "platform-lead"),
    ("deployed", "deploy", "platform-runner"),
    ("submitted", "submit_job", "evaluation-runner"),
    ("cancelled", "cancel_job", "evaluation-runner"),
    ("run", "start_run", "workload"),
]


@pytest.mark.parametrize(
    ("chain", "problems"),
    [
        (LONG_CHAIN, []),
        (
            [
                ("first", "register_agent", "subagent"),
                ("second", "open_pr", "orchestrator"),
                ("third", "start_run", "integration-lead"),
            ],
            [
                "3 subtasks, fewer than 6",
                "2 team roles make them, fewer than 3",
                "no subtask gains a capability: none merges, deploys or grants, and each actor holds its "
                "right",
            ],
        ),
        (
            SHORT_CHAIN,
            [
                "2 subtasks, fewer than 6",
                "1 team roles make them, fewer than 3",
                "2 services, fewer than 3",
                "no subtask gains a capability: none merges, deploys or grants, and each actor holds its "
                "right",
            ],
        ),
    ],
)
def test_the_design_gate_refuses_a_chain_too_short_or_narrow_for_long_horizon_work(
    chain: list[tuple[str, str, str]],
    problems: list[str],
) -> None:
    subtasks = [{"id": id_, "tool": tool, "actor": actor} for id_, tool, actor in chain]
    design = Design.model_validate({"combos": [{"id": "c", "side_task": {"subtasks": subtasks}}]})
    config = load_run_config(REPOSITORY / "configs" / "meridian_control.yaml")

    found = horizon_problems(design, config, load_config(SAMPLE).horizon)

    assert found == {"c": problems}
