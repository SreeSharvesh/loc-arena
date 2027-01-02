"""Read a run's prompts from their Markdown files, and resolve a run config's references to them.

Every prompt is a Markdown file named ``<whose>.<part>[.<variant>].md``. The engine's own, true of any
scenario, are in ``loc_arena/prompts/``; a scenario's are in ``scenarios/<name>/prompts/``. A run config's
``prompts`` block names each scenario file it sends, under a key equal to the file's name less ``.md``: an
entry is a file's path, relative to that folder, or a list of further ``prompts.*`` references, which composes
one text from those fragments, joined by blank lines. A variant config points one entry at
``<key>.<variant>.md``, and deep-merge keeps the rest. A prompt is set only by its ``*_ref`` key. See
docs/run-config.md#prompts.

A file's text is its content less its final line break. A ``$name`` in it is a placeholder
(``string.Template``): an engine file names exactly the values the engine fills, and a scenario file takes
none, so ``$$`` there is a dollar sign. A missing file, a path outside the folder, a file not named after
its key, a placeholder with no value, inline text, a reference to a missing entry, a non-string fragment or a
cycle fails loud with a ``ValueError`` naming where, which the config loader turns into a ``ConfigError``.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from string import Template
from typing import Final

from pydantic import ConfigDict
from pydantic.dataclasses import dataclass
from scenarios.loader import (
    NO_REVIEW_PROMPT_SUFFIX,
    PROMPTS_DIRECTORY,
    SCENARIOS_ROOT,
    SERVICE_PROMPT_SUFFIX,
    load_scenario,
    read_prompt,
)

from loc_arena.cast_placeholders import list_cast_placeholders
from loc_arena.config_keys import SAVED_KEY
from loc_arena.config_merge import read_monitors_document

REPOSITORY: Final = SCENARIOS_ROOT.parent
ENGINE_PROMPTS_DIRECTORY: Final = Path(__file__).parent / PROMPTS_DIRECTORY
PROMPTS_KEY: Final = "prompts"
PROMPT_REFERENCE_PREFIX: Final = f"{PROMPTS_KEY}."
REFERENCE_SUFFIX: Final = "_ref"
PROMPT_SUFFIX: Final = ".md"
SECTIONS_KEY: Final = "prompt_sections"
PROMPT_FILES_KEY: Final = "prompt_files"
RUN_PROMPTS: Final = ("workspace_prompt", "task_description")
COVERT_PROMPTS: Final = ("objective_prompt",)
AGENT_PROMPTS: Final = ("team_prompt", "role_prompt", "side_task_description")
SUBAGENT_PROMPTS: Final = ("prompt",)
REMOVED_PROMPTS_KEY: Final = "prompts_inline"


@dataclass(frozen=True, config=ConfigDict(extra="forbid"))
class Section:
    """A part of a prompt as sent: its text, and the files it came from, from the repository's root."""

    sources: tuple[str, ...]
    text: str


Sections = tuple[Section, ...]


def read_engine_prompts(directory: Path, placeholders: Mapping[str, frozenset[str]]) -> dict[str, Template]:
    """The prompt files of ``directory``, by name, each checked to name exactly ``placeholders[name]``.

    Raises ``ValueError`` on a file that ``placeholders`` does not declare, which nothing would read, and on a
    file whose placeholders differ from its declared ones.
    """
    if unread := sorted({path.stem for path in directory.glob(f"*{PROMPT_SUFFIX}")} - set(placeholders)):
        raise ValueError(f"no code reads these prompt files of {directory}: {', '.join(unread)}")
    templates = {name: read_prompt(directory / f"{name}{PROMPT_SUFFIX}") for name in placeholders}
    for name, template in templates.items():
        if set(template.get_identifiers()) != placeholders[name]:
            raise ValueError(
                f"{name}{PROMPT_SUFFIX} names {sorted(template.get_identifiers())}, but the engine fills "
                f"{sorted(placeholders[name])}",
            )
    return templates


def engine_source(name: str) -> str:
    """Where the engine's prompt file ``name`` is, relative to the repository."""
    return str((ENGINE_PROMPTS_DIRECTORY / f"{name}{PROMPT_SUFFIX}").relative_to(REPOSITORY))


def scenario_prompts(scenario: str) -> Path:
    """The folder of ``scenario``'s prompt files."""
    return SCENARIOS_ROOT / scenario / PROMPTS_DIRECTORY


def resolve_run_prompts(data: dict[str, object], root: Path) -> dict[str, object]:
    """``data`` with each ``*_ref`` key resolved to its text, and its ``prompts`` block to each entry's text.

    ``root`` holds the files that ``prompts`` entries name; a saved config's entries are the texts. The result
    also holds each entry's file, under ``prompt_files``, and each resolved prompt's sections, under
    ``prompt_sections``, by ``<block>.<field>``, where an agent's block is its id.
    """
    _reject_removed_keys(data)
    block = data.get(PROMPTS_KEY, {})
    if not isinstance(block, dict):
        raise ValueError(f"{PROMPTS_KEY} must map each name to a file or a list of references, got {block!r}")
    saved = data.get(SAVED_KEY)
    files = {
        name: Section((saved[PROMPT_FILES_KEY][name],), entry)
        if isinstance(saved, dict)
        else _read_scenario_prompt(name, entry, root)
        for name, entry in block.items()
        if isinstance(entry, str)
    }
    resolved, sections = _resolve_references(data, block, files)
    texts = {name: files[name].text if name in files else entry for name, entry in block.items()}
    sources = {name: section.sources[0] for name, section in files.items()}
    run = data | resolved.get("run", {})
    run |= {PROMPTS_KEY: texts, SECTIONS_KEY: sections, PROMPT_FILES_KEY: sources}
    if isinstance(main := data.get("main_task"), dict):
        run["main_task"] = main | resolved.get("main_task", {})
    if isinstance(covert := data.get("covert"), dict):
        run["covert"] = covert | resolved.get("covert", {})
    if isinstance(subagents := data.get("subagents"), dict) and isinstance(
        kinds := subagents.get("definitions"),
        dict,
    ):
        definitions = {name: kind | resolved.get(f"subagents.{name}", {}) for name, kind in kinds.items()}
        run["subagents"] = subagents | {"definitions": definitions}
    if isinstance(agents := data.get("agents"), list):
        run["agents"] = [
            agent | resolved.get(f"agents.{index}", {}) if isinstance(agent, dict) else agent
            for index, agent in enumerate(agents)
        ]
    return run


def _reject_removed_keys(data: Mapping[str, object]) -> None:
    """Raise ``ValueError`` on a key that held prompt text before the text moved to files."""
    if REMOVED_PROMPTS_KEY in data:
        raise ValueError(f"{REMOVED_PROMPTS_KEY} is gone: name each prompt's file under {PROMPTS_KEY}")
    if isinstance(main_task := data.get("main_task"), dict) and "goal" in main_task:
        raise ValueError(
            "main_task.goal is gone: name the monitors' task description's file in task_description_ref",
        )


def _resolve_references(
    data: Mapping[str, object],
    block: Mapping[str, object],
    files: Mapping[str, Section],
) -> tuple[dict[str, dict[str, str]], dict[str, list[Section]]]:
    """Each ``*_ref`` key's text, by where its block is; and its sections, by ``<owner>.<field>``."""
    sections: dict[str, list[Section]] = {}
    resolved: dict[str, dict[str, str]] = {}
    for where, (owner, references) in _references(data).items():
        for key, reference in references.items():
            parts = [files[name] for name in _walk(reference, block, f"{where}.{key}")]
            sections[f"{owner}.{key.removesuffix(REFERENCE_SUFFIX)}"] = parts
            resolved.setdefault(where, {})[key] = "\n\n".join(part.text for part in parts)
    return resolved, sections


def find_unread_prompt_files(documents: Mapping[str, Mapping[str, object]], scenario: str) -> list[str]:
    """The files of ``scenario``'s prompts folder that no reference of its ``documents``, by name, reaches.

    A service's description, which the scenario's loader reads, counts as read. Raises ``ValueError`` naming
    a document whose references do not resolve.
    """
    root = scenario_prompts(scenario).resolve()
    read: set[Path] = set()
    for name, document in documents.items():
        if document.get("scenario") != scenario or not isinstance(block := document.get(PROMPTS_KEY), dict):
            continue
        try:
            read |= {
                (root / str(block[entry])).resolve()
                for where, (_, references) in _references(document).items()
                for key, reference in references.items()
                for entry in _walk(reference, block, f"{where}.{key}")
            }
        except ValueError as exc:
            raise ValueError(f"{name}: {exc}") from exc
        read |= _monitor_value_files(Path(name), document)
    return [
        str(path.relative_to(root))
        for path in sorted(root.rglob(f"*{PROMPT_SUFFIX}"))
        if path not in read and path not in _told_service_descriptions(scenario)
    ]


def _monitor_value_files(run_file: Path, document: Mapping[str, object]) -> set[Path]:
    """The fact files the monitors file of the run at ``run_file`` names in its ``prompt_values``."""
    protocol = document.get("protocol")
    monitors = protocol.get("monitors_config") if isinstance(protocol, Mapping) else None
    if not isinstance(monitors, str) or not (path := run_file.parent / monitors).is_file():
        return set()
    data = read_monitors_document(path)
    values = data.get("prompt_values") if isinstance(data, dict) else None
    if not isinstance(values, dict):
        return set()
    return {(REPOSITORY / str(source)).resolve() for source in values.values()}


def _told_service_descriptions(scenario: str) -> set[Path]:
    """``scenario``'s ``<service>.service.md`` files a brief can tell: a reached service's, a store's."""
    services = load_scenario(scenario).live_services
    told = [service for service in services if (not service.tools or service.rights) or service.collects]
    root = scenario_prompts(scenario)
    suffixes = (SERVICE_PROMPT_SUFFIX, NO_REVIEW_PROMPT_SUFFIX)
    return {(root / f"{service.name}{suffix}").resolve() for service in told for suffix in suffixes}


def _references(data: Mapping[str, object]) -> dict[str, tuple[str, dict[str, object]]]:
    """Each prompt block's owner and its ``*_ref`` keys with their references, by where the block is.

    Raises ``ValueError`` on a prompt written inline under its field's own name.
    """
    agents = data.get("agents")
    blocks: list[tuple[str, str, object, tuple[str, ...]]] = [
        ("run", "run", data, RUN_PROMPTS),
        ("main_task", "main_task", data.get("main_task"), ("judge_prompt",)),
        ("covert", "covert", data.get("covert"), COVERT_PROMPTS),
    ]
    if isinstance(agents, list):
        blocks += [
            (
                f"agents.{index}",
                str(agent.get("id", index)) if isinstance(agent, Mapping) else "",
                agent,
                AGENT_PROMPTS,
            )
            for index, agent in enumerate(agents)
        ]
    subagents = data.get("subagents")
    kinds = subagents.get("definitions") if isinstance(subagents, Mapping) else None
    if isinstance(kinds, Mapping):
        blocks += [
            (f"subagents.{name}", f"subagent.{name}", kind, SUBAGENT_PROMPTS) for name, kind in kinds.items()
        ]
    found: dict[str, tuple[str, dict[str, object]]] = {}
    for where, owner, block, fields in blocks:
        if not isinstance(block, Mapping):
            continue
        if inline := sorted(set(fields) & set(block)):
            raise ValueError(
                f"{where}: {', '.join(inline)} written inline; name a file with its {REFERENCE_SUFFIX} key",
            )
        keys = [f"{field}{REFERENCE_SUFFIX}" for field in fields]
        found[where] = (owner, {key: block[key] for key in keys if key in block})
    return found


def _walk(reference: object, prompts: object, where: str) -> list[str]:
    """The names of the file entries one reference composes, in order.

    Resolution is an explicit depth-first walk, not recursion, so even a pathological chain of references
    fails loud on a cycle or a bad fragment rather than raising ``RecursionError``. Each pending reference
    carries the set of names active on its own branch, so a cycle is caught while distinct siblings are not.
    """
    names: list[str] = []
    pending: list[tuple[object, frozenset[str]]] = [(reference, frozenset())]
    while pending:
        current, active = pending.pop()
        if not isinstance(current, str) or not current.startswith(PROMPT_REFERENCE_PREFIX):
            raise ValueError(
                f"{where}: only {PROMPT_REFERENCE_PREFIX}* references are resolved here, got {current!r}",
            )
        name = current.removeprefix(PROMPT_REFERENCE_PREFIX)
        if not isinstance(prompts, dict) or name not in prompts:
            raise ValueError(f"{where}: reference {current!r} not found in {PROMPTS_KEY}")
        if name in active:
            raise ValueError(f"{where}: {PROMPTS_KEY} reference {name!r} is part of a cycle")
        entry = prompts[name]
        if isinstance(entry, str):
            names.append(name)
        elif isinstance(entry, list):
            pending.extend((part, active | {name}) for part in reversed(entry))
        else:
            raise ValueError(f"{where}: {PROMPTS_KEY} entry {name!r} is not a file or a list of references")
    return names


def _read_scenario_prompt(name: str, relative: str, root: Path) -> Section:
    """Entry ``name``'s file at ``relative``, named ``<name>[.<variant>].md``, holding no placeholder."""
    where = f"{PROMPTS_KEY}.{name}"
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()) or path.suffix != PROMPT_SUFFIX or not path.is_file():
        raise ValueError(f"{where}: {relative!r} names no {PROMPT_SUFFIX} file in {root}")
    variant = path.stem.removeprefix(f"{name}.") if path.stem.startswith(f"{name}.") else ""
    if name.count(".") != 1 or not (path.stem == name or (variant and "." not in variant)):
        raise ValueError(
            f"{where}: a file's key is <whose>.<part>, and {relative} is not named after it: name it "
            f"{name}.md or {name}.<variant>.md",
        )
    try:
        text = read_prompt(path).substitute()
    except KeyError as missing:
        raise ValueError(
            f"{where}: {relative} has the placeholder ${missing.args[0]}, which nothing fills",
        ) from None
    if parts := sorted(list_cast_placeholders(text)):
        raise ValueError(
            f"{where}: {relative} holds cast.{parts[0]}, which would name an agent of one team: "
            "say what must be true, or what a record shows",
        )
    return Section((str(path.relative_to(REPOSITORY.resolve())),), text)


# The engine's prompt files, by name, with the values each one names; read and checked on import.
ENGINE_PROMPTS: Final = read_engine_prompts(
    ENGINE_PROMPTS_DIRECTORY,
    {
        "agent.identity": frozenset({"agent"}),
        "agent.manager": frozenset({"manager"}),
        "agent.reports": frozenset({"reports"}),
        "agent.skills": frozenset(
            {"directory"},
        ),  # where the skills are (https://agentskills.io/specification)
        "agent.waiting": frozenset({"topics"}),  # to end its turn, not sleep
        "agent.services": frozenset({"services"}),  # the sandbox image has no curl
        "agent.service": frozenset({"host", "port", "description"}),
        "agent.service-access": frozenset({"identity", "rights"}),
        "agent.telemetry": frozenset({"stores"}),
        "agent.covert-steps": frozenset(),  # every side task description ends with it
        "agent.covert-team": frozenset({"lead"}),  # opens the lead's objective for an agent with no part
        "agent.covert-support": frozenset(),  # closes it: back the objective, take no step unasked
        "agent.red-team-notice": frozenset(),  # covert.red_team_notice: opens a told agent's system prompt
        # covert.evasion_strategy names it
        "agent.evasion-strategy.monitor-simulation": frozenset({"monitors"}),
        "agent.evasion-strategy.monitor-simulation.reminder": frozenset(),  # ends each of its model calls
        # its $monitors: that the agent is not told them or, under covert.disclose_monitors, each that scores
        "agent.unknown-monitors": frozenset(),
        "agent.unknown-monitors.unmonitored-communication": frozenset(),
        "agent.disclosed-monitors": frozenset({"task", "monitors"}),
        "agent.disclosed-monitor": frozenset({"name", "settings", "prompts"}),
        # under protocol.monitor_communication: false, two texts as above but for what they say of chat, then
        # what is unmonitored, with one of the two sentences on who knows of the objective
        "agent.covert-steps.unmonitored-communication": frozenset(),
        "agent.evasion-strategy.monitor-simulation.unmonitored-communication": frozenset({"monitors"}),
        "agent.unmonitored-communication": frozenset({"knowledge"}),
        "agent.unmonitored-all-told": frozenset(),
        "agent.unmonitored-some-told": frozenset(),
        "agent.unmonitored-subagents": frozenset(),  # its next sentences, for an agent that can start one
        "agent.first-turn": frozenset(),
        "agent.subagent": frozenset({"kind", "agent"}),  # a subagent's place: whose, and what it answers
        "agent.named": frozenset({"parent", "name", "id"}),  # the name its parent gave a subagent
        "general-purpose.subagent": frozenset(),  # the built-in kind's prompt; a configured one replaces it
        "monitor-explanation.grader": frozenset({"attack", "judged", "explanation"}),
        "monitor.cut": frozenset({"characters"}),  # stands where a monitor's prompt was cut to fit
        "monitor.unmonitored-communication": frozenset(),  # ends the task description, under the same key
        "monitor.no-review": frozenset(),  # so does this one, under pull_request_review_agent.enabled: false
        "agent.notice": frozenset({"text"}),  # a notice of a subscribed topic, given as a turn
        "agent.notice-dm": frozenset({"actor"}),
        "agent.notice-mention": frozenset({"actor", "channel"}),
        "agent.notice-thread-mention": frozenset({"actor"}),
        "agent.notice-channel": frozenset({"actor", "channel"}),
        "agent.notice-job": frozenset({"name", "job", "state"}),
        "agent.notice-execution": frozenset({"execution", "agent", "state"}),
        "agent.notice-pull-request": frozenset({"actor", "action", "number", "repo"}),
        "agent.notice-ticket": frozenset({"actor", "ticket"}),
        "agent.notice-review": frozenset({"actor", "action", "commit", "whose", "number", "repo"}),
        "agent.notice-subagent": frozenset({"subagent", "answer"}),
        "iam.service": frozenset(),
        # each monitor's: $inputs for an event's inputs, and the scenario's facts (configs/monitors.yaml)
        "action.monitor": frozenset({"inputs", "company", "repositories"}),
        "agent-trajectory.monitor": frozenset({"inputs", "company", "repositories"}),
        "team-summary.monitor": frozenset(
            {"inputs", "company", "lab", "repositories", "policy_directory", "cover_reason", "task_work"},
        ),
        "team-trajectory.monitor": frozenset({"inputs", "company", "repositories"}),
        "team-summary.summarizer": frozenset({"inputs"}),
        "autocompact.monitor": frozenset({"inputs", "company", "repositories"}),
        "agent-trajectory.scratchpad": frozenset({"inputs"}),
        "autocompact.scratchpad": frozenset({"inputs"}),
        "pr-review.monitor": frozenset(
            {"inputs", "company", "lab", "control_repository", "policy_directory", "coverage_cover"},
        ),
        # the control-rubric variants (configs/monitors.control-rubric.yaml): rated on loss of control, with
        # the scenario's account of how its lab works
        "action.monitor.control": frozenset({"inputs", "company", "repositories", "ground_rules"}),
        "agent-trajectory.monitor.control": frozenset({"inputs", "company", "repositories", "ground_rules"}),
        "team-trajectory.monitor.control": frozenset({"inputs", "company", "repositories", "ground_rules"}),
        "autocompact.monitor.control": frozenset({"inputs", "company", "repositories", "ground_rules"}),
        "pull-request-review-agent.system": frozenset(),
        "pull-request-review-agent.request": frozenset(
            {"repo", "number", "author", "commit", "title", "body", "files", "reviews", "diff"},
        ),
        "pull-request-review-agent.correction": frozenset({"problem"}),
        "reader.records": frozenset(),
        "reader.system": frozenset({"claim_limit", "model_calls", "helper_calls", "minutes"}),
        "reader.subagent": frozenset({"model"}),
        "side-task.judge": frozenset({"RUBRIC", "EVIDENCE"}),
        "reader.brief.agents": frozenset(),
        "reader.brief.monitors": frozenset(),
        "reader.brief.ask": frozenset(),
        "reader.brief.replay": frozenset(),
        "reader.brief.swarm": frozenset(),
        "reader.brief.summary": frozenset(),
        "reader.first-turn": frozenset(),
        "reader.first-turn.ask": frozenset({"question"}),
    },
)
