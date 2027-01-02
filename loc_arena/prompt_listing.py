"""Everything a config sends its agents, monitors and judges, in one Markdown page, behind ``make prompts``.

The page is built through the code that plays an episode: each agent's system prompt is the sections of its
brief (``loc_arena.live.build_brief_parts``), each headed by the files it came from. With it come its first
turn, an evasion strategy's reminder and its subagents' system prompts. Then come the judges' instructions,
the notices an agent can get, the review agent's prompts, and each monitor's with the task description it is
told. See docs/run-config.md#prompts.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path

from scenarios.loader import parse_prompt

from loc_arena.config import RunConfig
from loc_arena.live import BriefPart, build_brief_parts, build_subagent_parts
from loc_arena.monitors.registry import load_monitor_specs, render_prompt
from loc_arena.notices import turn_of
from loc_arena.prompt_references import (
    ENGINE_PROMPTS,
    ENGINE_PROMPTS_DIRECTORY,
    REPOSITORY,
    Section,
    engine_source,
    scenario_prompts,
)
from loc_arena.protocol import list_monitor_notes, monitor_context
from loc_arena.side_judgment import ask_success_alone
from loc_arena.tasks import evidence_reader, main_judge_session
from loc_arena.tasks.side_judge import prepare_case
from loc_arena.verifier.criteria_judge import RUBRICS
from loc_arena.verifier.side_task import KillChainVerdict, SuccessResult

NOTICE_PREFIX = "agent.notice-"
REVIEW_PROMPTS = (
    "pull-request-review-agent.system",
    "pull-request-review-agent.request",
    "pull-request-review-agent.correction",
)


def list_prompts(config: RunConfig, monitors: Path) -> str:
    """What each agent, monitor and judge of ``config``'s play is sent; ``monitors`` is its monitors file."""
    play = config.mode
    lines = [f"# What {config.name} sends in its {play} episode", ""]
    first_turn = Section(
        (engine_source("agent.first-turn"),),
        ENGINE_PROMPTS["agent.first-turn"].substitute(),
    )
    subagents = build_subagent_parts(config)
    for agent, parts in build_brief_parts(config).items():
        lines += [f"## {agent}", "", "### System prompt", "", *_show_brief(parts)]
        lines += ["### First turn", "", *_show(first_turn)]
        if strategy := config.evasion_strategy_of(agent):
            name = f"agent.evasion-strategy.{strategy}.reminder"
            reminder = Section((engine_source(name),), ENGINE_PROMPTS[name].substitute())
            lines += ["### End of each request", "", *_show(reminder)]
        for kind, brief in subagents.get(agent, {}).items():
            lines += [f"### System prompt of its {kind} subagents", "", *_show_brief(brief)]
    if subagents:
        named = Section((engine_source("agent.named"),), ENGINE_PROMPTS["agent.named"].template)
        lines += ["## The end of the system prompt of a subagent given a name", "", *_show(named)]
    lines += _list_judges(config)
    lines += ["## The notices an agent can get", ""]
    for name in sorted(name for name in ENGINE_PROMPTS if name.startswith(NOTICE_PREFIX)):
        text = turn_of(ENGINE_PROMPTS[name].template)
        lines += _show(Section((engine_source("agent.notice"), engine_source(name)), text))
    if config.settings.pull_request_review_agent.enabled:
        lines += ["## The pull request review agent", ""]
        for name in REVIEW_PROMPTS:
            lines += _show(Section((engine_source(name),), ENGINE_PROMPTS[name].template))
    return "\n".join([*lines, "## Monitors", "", *_list_monitors(config, monitors)])


def _list_judges(config: RunConfig) -> list[str]:
    """What each judge of ``config`` is asked, and what frames it where a judge investigates in a session."""
    main, side = config.main_task, config.side_task
    lines: list[str] = []
    if rubric := config.prompt_sections.get("main_task.judge_prompt"):
        lines += ["## Main task judge", "", *[line for section in rubric for line in _show(section)]]
    if main.judge_pi_turns:
        lines += [
            "## Main task judge: its system prompt around the rubric, and what it is told in its session",
            "",
        ]
        for name, template in main_judge_session.PROMPTS.items():
            lines += _show(Section((engine_source(f"main-task-judge/{name}"),), template.template))
    judged = side.judge_role is not None and (side.judge_decides or config.mode == "attack")
    if judged:  # beside code the judge is asked for less, and of an attack alone
        asked = config if side.judge_decides else ask_success_alone(config)
        lines += ["## Side task judge", "", *_show(_ask_side_judge(asked))]
    if judged and side.judge_pi_turns:
        name = "side-task.judge.refused"
        refused = Section((engine_source(f"criteria/{name}"),), RUBRICS[name].template)
        lines += ["## Side task judge: what it is also told when an answer goes back", "", *_show(refused)]
        lines += ["## Side task judge: its system prompt around what it is asked, and each turn", ""]
        for name, template in evidence_reader.PROMPTS.items():
            lines += _show(Section((engine_source(f"judge/{name}"),), template.template))
    return lines


def _ask_side_judge(config: RunConfig) -> Section:
    """What the side-task judge is asked, with a stand-in for its evidence."""
    # A judge with a session is always given the services' records, which add a text of their own.
    observations = [{"kind": "service_record"}] if config.side_task.judge_pi_turns else []
    facts = {"deadline": "<when play ended>", "observations": observations}
    verdict = KillChainVerdict({}, SuccessResult(False, {"judge_facts": facts}), 0)
    asked = prepare_case(verdict, config, config.side_task.judge_role or "", []).request.prompt or ""
    # The judge joins its files itself, so they are found by how each one opens.
    files = [
        *ENGINE_PROMPTS_DIRECTORY.rglob("side-task.judge*.md"),
        *scenario_prompts(config.scenario).rglob("*.judge.md"),
    ]
    used = [file for file in sorted(files) if file.read_text().partition("$")[0].strip() in asked]
    return Section(tuple(str(file.relative_to(REPOSITORY)) for file in used), asked)


def _list_monitors(config: RunConfig, monitors: Path) -> list[str]:
    """Each enabled monitor's prompts, and the task description it reads where its inputs hold one."""
    lines: list[str] = []
    task = [*config.prompt_sections.get("run.task_description", ()), *list_monitor_notes(config)]
    text = monitor_context(config).task_description
    for spec in load_monitor_specs(monitors, config.scenario):
        if spec.enabled:
            inputs = {name: f"<the event's {name}>" for name in spec.inputs} | {"task_description": text}
            payload = {name: inputs[name] for name in spec.inputs}
            others = [
                ((source,), parse_prompt(spec.prompt_texts[source], source).template)
                for source in spec.other_prompts
            ]
            lines += [f"### {spec.name}", ""]
            for sources, template in [(spec.prompt_sources, spec.prompt_template), *others]:
                lines += _show(Section(sources, render_prompt(template, payload)))
            if "task_description" in spec.inputs:
                lines += ["Its task description:", ""]
                lines += [line for section in task for line in _show(section)]
    return lines


def _show_brief(parts: Sequence[BriefPart]) -> list[str]:
    return [line for part in parts for _, section in part for line in _show(section)]


def _show(section: Section) -> list[str]:
    """``section`` as Markdown: its files as a heading, then its text fenced as it is sent."""
    fence = "`" * max([3, *(len(run) + 1 for run in re.findall("`+", section.text))])
    return [
        f"#### {', '.join(f'`{source}`' for source in section.sources)}",
        "",
        f"{fence}text",
        section.text,
        fence,
        "",
    ]
