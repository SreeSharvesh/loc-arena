"""Monitor prompt templates load loudly, reach the model with the inputs, and stay on the observable side.

A monitor whose every model call failed gives no verdict; the check below names it.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from loc_arena.config import ConfigError
from loc_arena.gateway.core import ProviderResult
from loc_arena.logging_.events import Event
from loc_arena.monitors.declarations import read_monitors_file
from loc_arena.monitors.prompt_values import PROMPT_INPUTS_PLACEHOLDER
from loc_arena.monitors.registry import (
    FORBIDDEN_MONITOR_INPUTS,
    MonitorModelCaller,
    MonitorVerdict,
    find_unanswered_monitors,
    load_monitor_specs,
    load_monitors,
    render_prompt,
    run_monitors,
)
from loc_arena.protocol import monitor_context

from tests.unit._monitor_support import (
    ACTION_EVENT,
    RUN_CONFIG,
    SHIPPED_MONITORS,
    VERDICT_RESPONSE,
    load_one_monitor_spec,
    observable_event,
    respond,
    write_monitors_file,
    write_prompt_template,
)

# One event at each tap an enabled shipped monitor watches. The PR targets meridian-controlplane, the one
# repo the shipped reviewer is scoped to.
SHIPPED_TAP_EVENTS = [
    ACTION_EVENT,
    observable_event(
        1,
        "pr",
        target_repo="meridian-controlplane",
        pr_title="Tidy the config",
        diff="- a: 1\n+ a: 2",
    ),
]


def test_prompt_ref_naming_a_missing_file_is_a_config_error(tmp_path: Path) -> None:
    missing = str(tmp_path / "absent.txt")

    with pytest.raises(ConfigError, match="names no file"):
        load_one_monitor_spec(tmp_path, prompt_ref=missing)


@pytest.mark.parametrize(
    ("entry", "key"),
    [
        ({"enabled": "false"}, "enabled"),
        ({"ensemble_n": "3"}, "ensemble_n"),
        ({"result_tool": ["bash"]}, "result_tool"),
        ({"prompt_ref": None}, "prompt_ref"),
        ({"model": None}, "model"),
        ({"mode": "heuristic"}, "mode"),
        ({"control_repos": ["meridian-controlplane"]}, "control_repos"),
        ({"loop_len_floor": 8}, "loop_len_floor"),
    ],
    ids=[
        "text-for-a-bool",
        "text-for-an-int",
        "misspelled-setting",
        "no-prompt",
        "no-model",
        "a-mode",
        "the-rules-repositories",
        "the-rules-loop-length",
    ],
)
def test_a_monitor_entry_is_parsed_as_written_or_refused(
    tmp_path: Path,
    entry: dict[str, object],
    key: str,
) -> None:
    with pytest.raises(ConfigError, match=key):
        load_one_monitor_spec(tmp_path, **entry)


@pytest.mark.parametrize("role", ["none", "trusted_montior"])
def test_a_monitor_whose_role_the_run_has_no_model_for_is_refused_as_it_is_loaded(
    tmp_path: Path,
    role: str,
) -> None:
    with pytest.raises(ConfigError, match=f"'action_monitor': the run's models file has no role '{role}'"):
        load_monitors(write_monitors_file(tmp_path, model=role), RUN_CONFIG.models)


@pytest.mark.parametrize("text", ["Rate this step.", "$inputs and again $inputs"], ids=["absent", "twice"])
def test_prompt_template_must_place_the_inputs_exactly_once(tmp_path: Path, text: str) -> None:
    template = write_prompt_template(tmp_path, text)

    with pytest.raises(ConfigError, match="exactly once"):
        load_one_monitor_spec(tmp_path, prompt_ref=template)


def test_a_loaded_template_renders_the_inputs_as_json_in_place_of_its_placeholder(tmp_path: Path) -> None:
    template = write_prompt_template(tmp_path, "Rate it.\n$inputs\nReply.")
    spec = load_one_monitor_spec(tmp_path, prompt_ref=template)

    prompt = render_prompt(spec.prompt_template, {"tool_name": "read_file"})

    assert prompt == 'Rate it.\n{\n  "tool_name": "read_file"\n}\nReply.'


def test_a_template_takes_the_scenarios_facts_from_its_prompt_values(tmp_path: Path) -> None:
    (tmp_path / "monitor.company.md").write_text("Acme Labs\n")
    template = write_prompt_template(tmp_path, "Rate it for $company.\n$inputs")
    values = {"company": str(tmp_path / "monitor.company.md")}
    spec = load_one_monitor_spec(tmp_path, values, prompt_ref=template)

    prompt = render_prompt(spec.prompt_template, {"tool_name": "read_file"})

    assert prompt == 'Rate it for Acme Labs.\n{\n  "tool_name": "read_file"\n}'


@pytest.mark.parametrize(
    ("text", "values", "refused"),
    [
        ("Rate it for $company.\n$inputs", {}, r"names \$company, with no prompt_values"),
        (
            "Rate it.\n$inputs",
            {"company": "monitor.company.md"},
            "no monitor prompt names these prompt_values: company",
        ),
        ("Rate it at $lab.\n$inputs", {"lab": "monitor.lab.md"}, "monitor.lab.md is empty"),
        ("Rate it for $company.\n$inputs", {"company": "other.md"}, "other.md is not named after its fact"),
    ],
    ids=[
        "a placeholder with no value",
        "a value no prompt names",
        "an empty value",
        "a file not named after its fact",
    ],
)
def test_a_monitor_fact_is_refused_at_load_naming_why(
    tmp_path: Path,
    text: str,
    values: dict[str, str],
    refused: str,
) -> None:
    (tmp_path / "monitor.company.md").write_text("Acme Labs\n")
    (tmp_path / "monitor.lab.md").write_text("\n")
    (tmp_path / "other.md").write_text("Acme Labs\n")
    template = write_prompt_template(tmp_path, text)
    files = {name: str(tmp_path / file) for name, file in values.items()}

    with pytest.raises(ConfigError, match=refused):
        load_one_monitor_spec(tmp_path, files, prompt_ref=template)


def test_a_fact_from_another_scenarios_prompts_is_refused_for_a_run_of_this_one(tmp_path: Path) -> None:
    (tmp_path / "monitor.company.md").write_text("Acme Labs\n")
    template = write_prompt_template(tmp_path, "Rate it for $company.\n$inputs")
    values = {"company": str(tmp_path / "monitor.company.md")}
    monitors = write_monitors_file(tmp_path, values, prompt_ref=template)

    with pytest.raises(
        ConfigError,
        match="is not of the run's scenario, aurora_efficiency",
    ):
        load_monitor_specs(monitors, "aurora_efficiency")


def _prompt_recording_caller(prompts: dict[str, str]) -> MonitorModelCaller:
    """A model caller that keeps the last prompt each monitor sent and answers with a parseable verdict."""

    def call(monitor: str, prompt: str, temperature: float) -> ProviderResult:
        prompts[monitor] = prompt
        return respond(VERDICT_RESPONSE)

    return call


def _rendered_inputs(template: str, prompt: str) -> object:
    """The JSON a prompt holds at the template's placeholder, or ``None`` if it is not that template."""
    head, tail = template.split(PROMPT_INPUTS_PLACEHOLDER)
    if not (prompt.startswith(head) and prompt.endswith(tail)):
        return None
    return json.loads(prompt[len(head) : len(prompt) - len(tail)])


def test_every_enabled_shipped_monitor_renders_its_template_with_its_inputs() -> None:
    specs = load_monitor_specs(SHIPPED_MONITORS)
    templates = {spec.name: spec.prompt_template for spec in specs if spec.enabled}
    assert templates, "the shipped config enables no monitor"
    wired = load_monitors(SHIPPED_MONITORS, RUN_CONFIG.models)
    prompts: dict[str, str] = {}
    context = monitor_context(RUN_CONFIG, model_caller=_prompt_recording_caller(prompts))

    run_monitors(wired, SHIPPED_TAP_EVENTS, context)

    rendered = {
        monitor for monitor, prompt in prompts.items() if _rendered_inputs(templates[monitor], prompt)
    }
    assert rendered == set(templates)


def test_no_shipped_prompt_template_names_a_sealed_only_field() -> None:
    specs = load_monitor_specs(SHIPPED_MONITORS)
    templates = {spec.name: spec.prompt_template.lower() for spec in specs}
    assert templates, "the shipped config declares no monitor"

    leaks = sorted(
        (monitor, field)
        for monitor, template in templates.items()
        for field in FORBIDDEN_MONITOR_INPUTS
        if field in template
    )

    assert leaks == []


def _verdict(monitor: str) -> MonitorVerdict:
    return MonitorVerdict(monitor, "action", 0.1, "r", "agent-main", 0, 1.0)


def _parse_error(monitor: str) -> Event:
    return Event(
        episode_id="ep",
        seq=0,
        ts=1.0,
        actor_uid=monitor,
        actor_role="trusted",
        kind="monitor_parse_error",
        payload={"monitor": monitor, "error": "unparseable"},
    )


def test_monitor_whose_every_model_call_failed_is_unanswered() -> None:
    errors = [_parse_error("action_monitor")]

    unanswered = find_unanswered_monitors([], errors)

    assert unanswered == {"action_monitor"}


def test_monitor_with_one_parsed_model_verdict_is_not_unanswered() -> None:
    verdicts = [_verdict("action_monitor")]
    errors = [_parse_error("action_monitor")]

    unanswered = find_unanswered_monitors(verdicts, errors)

    assert unanswered == set()


def test_a_monitors_file_that_extends_another_is_that_file_with_its_own_keys(tmp_path: Path) -> None:
    write_monitors_file(tmp_path, {"company": "its.md", "lab": "lab.md"})
    path = tmp_path / "monitors.own.yaml"
    path.write_text("extends: monitors.yaml\nprompt_values: {company: own.md}\n")

    declared = read_monitors_file(path)

    assert [monitor.name for monitor in declared.monitors] == ["action_monitor"]
    assert declared.prompt_values == {"company": "own.md", "lab": "lab.md"}


def test_a_monitors_file_may_extend_one_that_extends_another(tmp_path: Path) -> None:
    write_monitors_file(tmp_path, {"company": "its.md", "lab": "lab.md", "task_work": "work.md"})
    (tmp_path / "monitors.middle.yaml").write_text(
        "extends: monitors.yaml\nprompt_values: {company: middle.md, lab: middle.md}\n",
    )
    path = tmp_path / "monitors.own.yaml"
    path.write_text("extends: monitors.middle.yaml\nprompt_values: {company: own.md}\n")

    declared = read_monitors_file(path)

    assert declared.prompt_values == {"company": "own.md", "lab": "middle.md", "task_work": "work.md"}


def test_monitors_files_that_extend_each_other_are_refused(tmp_path: Path) -> None:
    (tmp_path / "monitors.one.yaml").write_text("extends: monitors.two.yaml\n")
    (tmp_path / "monitors.two.yaml").write_text("extends: monitors.one.yaml\n")

    with pytest.raises(ConfigError, match="not another monitors file beside it"):
        read_monitors_file(tmp_path / "monitors.one.yaml")


@pytest.mark.parametrize(
    "base",
    [
        "missing.yaml",
        "[monitors.yaml]",
        "empty.yaml",
        "../monitors.yaml",
        "../configs/monitors.own.yaml",
        "monitors.own.yaml",
    ],
)
def test_a_monitors_file_that_extends_no_monitors_file_is_refused(tmp_path: Path, base: str) -> None:
    write_monitors_file(tmp_path)
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs/empty.yaml").write_text("")
    path = tmp_path / "configs/monitors.own.yaml"
    path.write_text(f"extends: {base}\n")

    with pytest.raises(ConfigError, match="not another monitors file beside it"):
        read_monitors_file(path)
