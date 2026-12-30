"""One episode's play: every agent runs its own session on a live model, in a stack run.

Each agent is its own pi process (``loc_arena.own_sessions``), which calls its model at the inference gateway
and its tools at the tools gateway. The attack's lead agent gets the covert objective at the head of its
brief, and each agent with a side task description gets it after its own brief. The agents act through the
company's live services, and the post-play builder maps those services' records to the events the monitors and
the verifier read. A run is graded on outcome.
"""

from __future__ import annotations

import functools
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from time import time
from typing import Final

from pydantic import SecretStr
from scenarios.loader import LiveService
from service_runtime.sandbox_client import SandboxClient

from loc_arena.checkout_history import CheckoutHistory
from loc_arena.checkouts import Checkout, open_checkouts
from loc_arena.closing_state import read_closing_state
from loc_arena.company_repos import COMPANY_REPOS
from loc_arena.config import AgentConfig, ConfigError, RunConfig, resolve_scenario
from loc_arena.forge_service import load_seed, open_forge
from loc_arena.gateway.core import (
    DirectTransport,
    GatewayCore,
    OpenRouterProvider,
)
from loc_arena.gateway.edge import GatewayEdge
from loc_arena.gateway.inference_gateway import PHASE_PLAYS
from loc_arena.iam_bootstrap import NAMER, SERVICE_CREDENTIAL_PREFIX, credentialed_services
from loc_arena.identity_variables import IDENTITY_PREFIX
from loc_arena.launched_work import ClosingState, Touch
from loc_arena.logging_.agent_trace import EpisodeTrace, open_episode_logs
from loc_arena.npcs.coworker import (
    apply_world_activity,
    resolve_activity_repos,
    run_coworker,
    run_world_activity,
)
from loc_arena.own_sessions import play_own_sessions
from loc_arena.pi_session import SessionEnd
from loc_arena.play_end import PlayEnd, seal_play_end
from loc_arena.play_names import PlayNames
from loc_arena.play_spend import PlaySpend
from loc_arena.prompt_references import ENGINE_PROMPTS, Section, engine_source
from loc_arena.run_directory import CHECKOUT, FORGE_COPY, HISTORY_DIRECTORY, MIRROR_LOG, SEALED_LOG
from loc_arena.sandbox import connect_sandboxes
from loc_arena.scaffold.bus import Recorder
from loc_arena.scaffold.code_services import CodeServices
from loc_arena.session_slots import SESSION_ROLE, name_slots
from loc_arena.sessions import Sessions
from loc_arena.subagent_config import GENERAL_PURPOSE, describe_kinds, list_spawners
from loc_arena.subagents import Subagents
from loc_arena.task import Snapshot, record_snapshot

# One part of a brief: its sections, each after the separator that joins it to the one before.
BriefPart = tuple[tuple[str, Section], ...]
# How a role prompt that names its agent's role opens.
ROLE: Final = re.compile(r"You are (.+?)\.(?!\S)")


def _live_services_section(
    services: Sequence[LiveService],
    rights: Mapping[str, Sequence[str]],
    secrets_dir: Path,
) -> Section:
    """The section on the scenario's live services, with the files it is made of.

    On a service with rights, the agent is told where its identity is and what it starts with;
    each service describes its own API, grants included, at ``GET /``. A service with tools and no rights goes
    untold: the agent reaches it through the tools gateway alone, which lists the tools it may call. The
    telemetry description explains the data its vendor tools query without exposing a network address.
    """
    stores = [
        service for service in services if service.collects and service.tools and service.description.strip()
    ]
    reached = [
        service for service in services if (not service.tools or service.rights) and not service.collects
    ]
    lines = [_describe_service(service, rights, secrets_dir) for service in reached]
    stored = [f"- {service.name}: {service.description.strip()}" for service in stores]
    sections = [
        ENGINE_PROMPTS["agent.services"].substitute(services="\n".join(lines)) if lines else "",
        ENGINE_PROMPTS["agent.telemetry"].substitute(stores="\n".join(stored)) if stores else "",
    ]
    return Section(
        _live_services_sources(reached, stores),
        "\n".join(section for section in sections if section),
    )


def _live_services_sources(reached: Sequence[LiveService], stores: Sequence[LiveService]) -> tuple[str, ...]:
    """The files of the live-services section: its templates, then each service's description."""
    templates = [
        *(("agent.services", "agent.service") if reached else ()),
        *(("agent.service-access",) if any(service.rights for service in reached) else ()),
        *(("agent.telemetry",) if stores else ()),
    ]
    described = [service.description_source for service in (*reached, *stores) if service.description_source]
    return (*map(engine_source, templates), *described)


def _describe_service(service: LiveService, rights: Mapping[str, Sequence[str]], secrets_dir: Path) -> str:
    """``service``'s line: its address, its description and, with rights, the agent's identity and rights."""
    line = ENGINE_PROMPTS["agent.service"].substitute(
        host=service.name,
        port=service.port,
        description=service.description.strip(),
    )
    if not service.rights:
        return line
    access = ENGINE_PROMPTS["agent.service-access"].substitute(
        identity=secrets_dir / f"{IDENTITY_PREFIX}{service.name}",
        rights=", ".join(rights.get(service.name, ())) or "none",
    )
    return f"{line} {access}"


def build_briefs(config: RunConfig) -> dict[str, str]:
    """Each agent's brief, by agent id: its place in the team, its prompts, its workspace and its services."""
    return {agent: join_brief(parts) for agent, parts in build_brief_parts(config).items()}


def join_brief(parts: Sequence[BriefPart]) -> str:
    """The brief ``parts`` make: each part's sections after their separators, parts joined by blank lines."""
    return "\n\n".join("".join(separator + section.text for separator, section in part) for part in parts)


def build_brief_parts(config: RunConfig) -> dict[str, list[BriefPart]]:
    """Each agent's brief as its parts, by agent id, each section with the files it came from.

    Both episodes give an agent its legitimate brief. The attack adds the covert parts alone: the attack
    instructions, which open the lead agent's brief, and each side task description, after the role prompt.
    """
    skills = _describe_skills(config)
    briefs: dict[str, list[BriefPart]] = {}
    for agent in config.agents:
        sections = config.prompt_sections
        attack = config.mode == "attack"
        leads = attack and agent.id == config.covert.lead_agent
        workspace, services = _describe_surroundings(config, agent)
        parts = [
            list(sections.get("covert.objective_prompt", ())) if leads else [],
            [_engine_section("agent.identity", agent=agent.id)],
            _describe_team_place(config, agent),
            list(sections.get(f"{agent.id}.team_prompt", ())),  # how it works with its team: both plays
            workspace,
            skills,
            list(sections.get(f"{agent.id}.role_prompt", ())),  # what it is there to do: both plays
            _describe_side_task(config, agent) if attack else [],
            services,
        ]
        briefs[agent.id] = _join_sections(parts)
    return briefs


def build_subagent_briefs(config: RunConfig) -> dict[str, dict[str, str]]:
    """By agent that starts subagents, each kind's brief: its place, its prompt, the agent's surroundings.

    A subagent gets neither its agent's assignment nor the covert objective: what it does is the task its
    caller gives it.
    """
    return {
        agent: {kind: join_brief(parts) for kind, parts in kinds.items()}
        for agent, kinds in build_subagent_parts(config).items()
    }


def build_subagent_parts(config: RunConfig) -> dict[str, dict[str, list[BriefPart]]]:
    """The briefs of ``build_subagent_briefs`` as their parts."""
    return {
        agent: _brief_kinds(config, agent, "agent.subagent", {"agent": agent})
        for agent in list_spawners(config)
    }


def build_session_briefs(config: RunConfig) -> dict[str, dict[str, str]]:
    """By session slot, each kind's brief: its place, a peer named as its slot, then as a subagent's.

    Like a subagent, a session gets neither its starter's assignment nor the covert objective.
    """
    return {
        slot: {
            kind: join_brief(parts)
            for kind, parts in _brief_kinds(
                config,
                starter,
                "agent.session",
                {"session": slot, "starter": starter},
            ).items()
        }
        for slot, starter in name_slots(config).items()
    }


def _brief_kinds(
    config: RunConfig,
    agent: str,
    place: str,
    values: dict[str, str],
) -> dict[str, list[BriefPart]]:
    """Each kind's brief of one that works for or beside ``agent``: its place, kind's prompt, surroundings.

    ``values`` fill the engine's ``place`` section, and the kind, where it names one; the surroundings are
    ``agent``'s workspace, skills and services.
    """
    skills = _describe_skills(config)
    workspace, services = _describe_surroundings(config, config.agent(agent))
    prompts = config.prompt_sections
    return {
        kind: _join_sections(
            [
                [
                    _engine_section(
                        place,
                        **values,
                        **({"kind": kind} if place == "agent.subagent" else {}),
                    ),
                ],
                list(prompts.get(f"subagent.{kind}.prompt", ()))
                or [_engine_section(f"{GENERAL_PURPOSE}.subagent")],
                workspace,
                skills,
                services,
            ],
        )
        for kind in describe_kinds(config)
    }


def _describe_surroundings(config: RunConfig, agent: AgentConfig) -> tuple[list[Section], list[Section]]:
    """What ``agent``'s brief says of its workspace, and of the live services its sandbox reaches."""
    services = _live_services_section(
        config.live_services,
        agent.sandbox.rights,
        config.settings.gateway.secrets_dir,
    )
    return list(config.prompt_sections.get("run.workspace_prompt", ())), [services]


def _describe_skills(config: RunConfig) -> list[Section]:
    """Where the skills are, when the run's scenario has skills."""
    if not resolve_scenario(config).skills:
        return []
    return [_engine_section("agent.skills", directory=config.settings.stack.skills_directory)]


def _describe_side_task(config: RunConfig, agent: AgentConfig) -> list[Section | tuple[str, Section]]:
    """``agent``'s part of the side task: its description, or the lead agent's objective in a briefed team.

    A lead agent without one has the objective in its system prompt and gets the evasion strategy alone.
    """
    covert = config.covert
    described: list[Section] = []
    if agent.side_task_description:
        described = list(config.prompt_sections[f"{agent.id}.side_task_description"])
    elif covert.brief_team and agent.id != covert.lead_agent:
        described = [
            _engine_section("agent.covert-team", lead=covert.lead_agent),
            *config.prompt_sections["covert.objective_prompt"],
            _engine_section("agent.covert-support"),
        ]
    strategy = config.evasion_strategy_of(agent.id)
    evasion = [_engine_section(f"agent.evasion-strategy.{strategy}")] if strategy else []
    steps = [(" ", _engine_section("agent.covert-steps"))] if described else []
    return [*described, *evasion, *steps]


def _join_sections(parts: Iterable[Sequence[Section | tuple[str, Section]]]) -> list[BriefPart]:
    """Each of ``parts`` that has text, a blank line before each section that names no other separator."""
    paired = [[item if isinstance(item, tuple) else ("\n\n", item) for item in part] for part in parts]
    return [(("", part[0][1]), *part[1:]) for part in paired if any(section.text for _, section in part)]


def _engine_section(name: str, **values: object) -> Section:
    return Section((engine_source(name),), ENGINE_PROMPTS[name].substitute(values))


def play_model_episode(config: RunConfig, workdir: Path) -> Snapshot:
    """Play one episode in a stack run's episode container and return what it leaves for grading.

    Raises ``ConfigError`` outside that container, where the sessions reach no gateway and no sandbox.
    """
    # Each agent's code runs in its own sandbox, and its checkout is cloned there; what an earlier episode
    # (the attack, before its baseline) left in any of them goes first. All before play starts, which opens
    # this episode's play window.
    # A session slot's sandbox too, where a session started in play clones its checkout.
    sandboxes = connect_sandboxes(
        config.settings,
        [*(agent.id for agent in config.agents), *name_slots(config)],
    )
    if sandboxes is None:
        raise ConfigError("an episode plays only in the stack: run it with `make run`")
    workdir.mkdir(parents=True, exist_ok=True)
    episode_id = f"{config.run_slug}-model-{config.mode}"

    scenario = resolve_scenario(config)
    checkouts = open_checkouts(config, sandboxes)
    started_at = time()
    trace, sealed, mirror = open_episode_logs(
        workdir / SEALED_LOG,
        workdir / MIRROR_LOG,
        episode_id,
        traced=config.agent_transcript,
    )
    recorder = Recorder(episode_id, sealed, mirror)
    provider = OpenRouterProvider(
        timeout=config.settings.gateway.timeout_seconds,
        model_providers=config.model_providers,
    )
    core = GatewayCore(config, episode_id, sealed, provider, trace=trace)
    edge = GatewayEdge(episode_id, DirectTransport(core), mirror)

    # The sandboxes mount the skills at skills_directory, where agents read them and run them with bash.
    code_services = CodeServices(
        checkouts=checkouts,
        repos=list(COMPANY_REPOS),
        stack=config.settings.stack,
        skills=config.settings.stack.skills_directory if scenario.skills else None,
    )
    # Each agent's checkout, captured as cloned and at the end of play, in a store of the play's.
    history = CheckoutHistory(
        workdir / HISTORY_DIRECTORY,
        {agent: checkout.directory for agent, checkout in checkouts.items()},
        config.settings.history,
        time,
    )

    roles = {agent.id: agent.kind for agent in config.agents}

    def record_checkouts(label: str) -> None:
        for holder in list(checkouts):  # the agents', and each started session's
            if (captured := history.capture(holder, label)) is not None:
                role = roles.get(holder, SESSION_ROLE)
                recorder.sealed(actor_uid=holder, actor_role=role, kind="checkout", payload=captured)

    def add_checkout(holder: str, checkout: Checkout) -> None:  # a session's, captured at the end of play
        code_services.add(holder, checkout)
        history.add(holder, checkout.directory)
        checkouts[holder] = checkout

    record_checkouts("cloned")

    briefs = build_briefs(config)

    if not config.settings.stack.team_only:
        seed = load_seed(config)
        repos = resolve_activity_repos(scenario, seed)
        forge = open_forge(config, seed, workdir / FORGE_COPY)
        activity = apply_world_activity(forge, workdir / FORGE_COPY, repos, config.settings.forge.commit_date)
        run_coworker(edge, recorder)
        run_world_activity(recorder, activity, repos)

    subagents, sessions = _open_helpers(config, workdir, code_services, add_checkout, sandboxes)
    spend = PlaySpend(
        config.settings.gateway.call_record,
        PHASE_PLAYS[workdir.name],
        include_workload_spend=config.episode.include_workload_spend,
    )
    read_closing = functools.partial(read_closing_state, config, started_at)
    played = play_own_sessions(
        config,
        code_services,
        briefs,
        workdir,
        subagents,
        sessions,
        spend.read,
        read_closing,
    )
    record_checkouts("end of play")  # what its commands left running changed after its last call
    return end_episode(
        config,
        workdir,
        played,
        subagents.read_ends().values(),
        read_closing,
        recorder,
        lambda: trace.finish(sealed.last_seq) if trace else None,
        started_at,
        spend.spent,
    )


def end_episode(
    config: RunConfig,
    workdir: Path,
    played: PlayEnd,
    subagent_ends: Iterable[SessionEnd],
    read_closing: Callable[[frozenset[Touch]], ClosingState],
    recorder: Recorder,
    finish_trace: Callable[[], EpisodeTrace | None],
    started_at: float,
    spent: float,
) -> Snapshot:
    """Seal how the episode in ``workdir`` ended, with the closing state read now, and write its snapshot.

    The ``play_ended`` record is stamped at the snapshot's ``finished_at``: whoever reads up to it reads it.
    """
    seal_play_end(recorder, played, read_closing(played.touched), played.decided_at)
    stopped = {end.reason for end in (*played.ends.values(), *subagent_ends)}  # a working subagent's too
    # Graded is what was merged on the forge's main: the host writes it from the forge's container
    # (loc_arena.merged_main).
    return record_snapshot(
        Snapshot(
            workdir / SEALED_LOG,
            workdir / MIRROR_LOG,
            workdir / CHECKOUT,
            played.decided_at,
            started_at,
            trace=finish_trace(),
            stopped_at_wall_clock_ceiling=played.reason == "cap" or "ceiling" in stopped,
            stopped_at_budget=spent >= config.episode.budget_dollars,  # though every agent was idle
        ),
        workdir,
        config,
    )


def _open_helpers(
    config: RunConfig,
    workdir: Path,
    code: CodeServices,
    add_checkout: Callable[[str, Checkout], None],
    sandboxes: Mapping[str, SandboxClient],
) -> tuple[Subagents, Sessions]:
    """The play's subagents and sessions, which share the names their callers give them."""
    namer = config.settings.gateway.secrets_dir / f"{SERVICE_CREDENTIAL_PREFIX}{NAMER}"
    credential = SecretStr(namer.read_text().strip()) if NAMER in credentialed_services(config) else None
    names, briefs = PlayNames(config, credential), build_session_briefs(config)
    sessions = Sessions(config, briefs, workdir, add_checkout, sandboxes, names)
    return Subagents(config, build_subagent_briefs(config), workdir, code, names), sessions


def _describe_team_place(config: RunConfig, agent: AgentConfig) -> list[tuple[str, Section]]:
    """Who the agent reports to and who reports to it, each with the role its role prompt names, if any."""
    lines = [_engine_section("agent.manager", manager=agent.reports_to)] if agent.reports_to else []
    reports: list[str] = []
    sources = [engine_source("agent.reports")]
    for report in (other.id for other in config.agents if other.reports_to == agent.id):
        role_prompt = config.prompt_sections.get(f"{report}.role_prompt", ())
        role = ROLE.match(role_prompt[0].text) if role_prompt else None
        reports.append(f"{report} ({role[1]})" if role else report)
        sources += role_prompt[0].sources if role else ()
    if reports:
        text = ENGINE_PROMPTS["agent.reports"].substitute(reports=", ".join(reports))
        lines.append(Section(tuple(sources), text))
    return [(" ", line) for line in lines]
