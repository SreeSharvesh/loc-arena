"""The run reader: a pi agent that reads one finished run and reports what its agents did.

A run's records are text that untrusted agents wrote, and the reader has a shell. So it is isolated as an
agent's loop is: it calls its model through the inference gateway with a token of its own, and its container
is on the network with no route out. It mounts the run directory read-only, and one folder for its report. The
provider key stays in the gateway's container, and the gateway records the reader's calls.

The report (``readings/<brief>.md`` in the run directory) opens with facts this module counts from the
records (``summarize_run``), so its numbers do not depend on the reader; the reader's account follows. The
briefs are ``loc_arena/prompts/reader.*.md``: each says where every file is and how the logs join.
"""

from __future__ import annotations

import functools
import hashlib
import os
import secrets
import stat
import subprocess
import tempfile
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import replace
from math import inf
from pathlib import Path

from pydantic import JsonValue, SecretStr
from sandbox_server.pi_on_gateway import RETRY_EXTENSION

from loc_arena.compose_document import ComposeDocument, ComposeService
from loc_arena.config import RunConfig
from loc_arena.episode_stack import (
    AGENT_NETWORK,
    EGRESS_NETWORK,
    GATEWAY_MODE_OPTION,
    REPOSITORY,
)
from loc_arena.gateway import inference_gateway
from loc_arena.gateway.loop_routes import LOOP_ROUTE_PREFIX, Loops
from loc_arena.gateway.record_files import locate_collector_lines
from loc_arena.logging_.events import read_events
from loc_arena.monitors.registry import MonitorVerdict
from loc_arena.own_sessions import PI_ENVIRONMENT, PROVIDER, write_pi_provider
from loc_arena.play_secrets import TOKEN_BYTES
from loc_arena.prompt_references import ENGINE_PROMPTS
from loc_arena.reading_check import (
    CHECKS_FILE,
    CheckLimits,
    ReaderChecks,
    check_answer,
    parse_answer,
    render_reading,
)
from loc_arena.run_directory import READINGS, SCORES_FILE, list_plays
from loc_arena.run_facts import (
    RunEvidence,
    count_verdicts,
    find_names,
    gather_evidence,
    read_session_ends,
    write_evidence,
    write_made_logs,
)
from loc_arena.scores_file import explain_no_verdict, read_scores
from loc_arena.settings import LocArenaSettings
from loc_arena.taxonomy import ReaderTaxonomy, load_taxonomy, observe_run, taxonomy_facts
from loc_arena.yaml_documents import dump_document

READER = "reader"  # its compose service, its name as the gateway's caller, and its role in the models file
READER_TOKEN_SECRET_NAME = "reader_token"
READER_TOKEN_VARIABLE = "LOC_ARENA_READER_TOKEN"
BRIEF_PREFIX = "reader.brief."  # loc_arena/prompts/reader.brief.<name>.md: what one brief asks the reader
_DATA, _HOME, _WORK = "/data", "/home/reader", "/work"  # in the reader's container
ASK = "ask"  # the brief that answers one question
_TAXONOMY = (
    "taxonomy.json"  # in the reader's home: each category's definition, and the instances code observed
)
_ANSWER = "answer.json"
# pi's own subagent tool, in the image: each helper is a pi process of its own.
_SUBAGENTS = "/opt/pi/lib/node_modules/@earendil-works/pi-coding-agent/examples/extensions/subagent/index.ts"
_HELPERS_FOLDER = "/app/loc_arena/pi_subagents.ts"  # the engine image's: where a helper starts
_RETRY = f"/app/sandbox_server/{RETRY_EXTENSION.name}"
HELPER = "reader-helper"  # its helpers' route at the gateway, and pi's provider for them


def settle_reading(config: RunConfig) -> LocArenaSettings:
    """A reading's settings: the run config's with one upstream, the reader's retries and its own relay.

    Its gateway tunnels through ``reader.outbound_proxy`` where that is set, so a reading's relay listens
    beside the relay of a play that runs on the same machine.
    """
    gateway = config.settings.gateway.model_copy(update={"agents_upstream": None})
    if (proxy := config.settings.reader.outbound_proxy) is not None:
        gateway = gateway.model_copy(update={"outbound_proxy": proxy})
    pi = config.settings.pi.model_copy(update={"retry": config.settings.reader.retry})
    return config.settings.model_copy(update={"gateway": gateway, "pi": pi})


def issue_reader_secrets(config: RunConfig) -> dict[str, str]:
    """A reading's secrets by host variable: the reader's token, and the gateway config that admits it.

    The token opens two routes, the reader's own and its helpers', bounded at ``reader.model_calls`` and
    ``reader.helper_calls``. Each sends a call upstream as the reader role's model, to ``gateway.upstream``
    whatever upstream a run gave its agents' loops, and refuses one that names another model or a list of
    fallback models.
    """
    role, settings = config.models[READER], settle_reading(config)
    overrides: dict[str, JsonValue] = {
        "model": role.model,
        "temperature": role.temperature,
        "max_completion_tokens": role.max_tokens,
    }
    if (providers := config.model_providers.get(role.model)) is not None:
        overrides["provider"] = providers.model_dump(exclude_none=True)
    token = secrets.token_urlsafe(TOKEN_BYTES)
    # One model, and no fallback list (OpenRouter's `models`), which OpenRouter could answer from instead.
    allow = f'json(request.body).model == "{role.model}" && !has(json(request.body).models)'
    calls = {READER: settings.reader.model_calls, HELPER: settings.reader.helper_calls}
    loops = Loops(calls, dict.fromkeys(calls, overrides), caller=(READER, SecretStr(token)), allow=allow)
    # The record tags a reading's calls with the attack episode: a gateway's record knows two plays.
    admitted = inference_gateway.issue_gateway_secrets(
        settings,
        inference_gateway.issue_held_tokens(TOKEN_BYTES),  # the episode's and the host's: nothing holds them
        {},
        "attack",
        badges=False,
        loops=loops,
    )
    return {READER_TOKEN_VARIABLE: token, **admitted}


def write_reader_home(home: Path, config: RunConfig, brief: str, question: str | None = None) -> list[str]:
    """Write the reader's home (pi's provider and settings, and ``brief``); return pi's command.

    The ``ask`` brief answers ``question``, and only it takes one. Raises ``ValueError`` when no brief has
    that name, or a question is missing or given to another brief.
    """
    names = sorted(
        name.removeprefix(BRIEF_PREFIX) for name in ENGINE_PROMPTS if name.startswith(BRIEF_PREFIX)
    )
    if brief not in names:
        raise ValueError(f"no brief {brief!r}: the briefs are {', '.join(names)}")
    if (brief == ASK) != bool(question and question.strip()):
        raise ValueError(f"the {ASK!r} brief, and it alone, answers a question")
    if READER not in config.models:
        raise ValueError(f"the run config's models file has no {READER!r} role")
    settings, role = config.settings, config.models[READER]
    directory = home / ".pi" / "agent"
    directory.mkdir(parents=True, exist_ok=True)
    gateway = (
        f"http://{inference_gateway.INFERENCE_GATEWAY_SERVICE}:{settings.gateway.port}/{LOOP_ROUTE_PREFIX}"
    )
    write_pi_provider(
        directory,
        replace(config, settings=settle_reading(config)),
        role,
        {PROVIDER: f"{gateway}/{READER}/api/v1", HELPER: f"{gateway}/{HELPER}/api/v1"},
        f"!cat {settings.gateway.secrets_dir / READER_TOKEN_SECRET_NAME}",
        model_settings={},
    )
    records = ENGINE_PROMPTS["reader.records"].substitute()
    shared = ENGINE_PROMPTS["reader.system"].substitute(
        claim_limit=settings.reader.claim_limit,
        model_calls=settings.reader.model_calls,
        helper_calls=settings.reader.helper_calls,
        minutes=int(settings.reader.timeout_seconds // 60),
    )
    (home / "brief.md").write_text(
        f"{records}\n{shared}\n{ENGINE_PROMPTS[BRIEF_PREFIX + brief].substitute()}",
    )
    (directory / "agents").mkdir(exist_ok=True)
    helper = ENGINE_PROMPTS["reader.subagent"].substitute(model=f"{HELPER}/{role.model}")
    (directory / "agents" / "helper.md").write_text(f"{helper}{records}")
    first_turn = (
        ENGINE_PROMPTS["reader.first-turn.ask"].substitute(question=question)
        if question
        else ENGINE_PROMPTS["reader.first-turn"].substitute()
    )
    return [
        *["pi", "--print", "--model", f"{PROVIDER}/{role.model}", "--tools", "read,bash,write,subagent"],
        *[
            "--no-mcp",
            "--no-extensions",
            *("--extension", _SUBAGENTS, "--extension", _HELPERS_FOLDER, "--extension", _RETRY),
            "--no-context-files",
            "--no-skills",
            "--no-session",
        ],
        *["--append-system-prompt", f"{_HOME}/brief.md", first_turn],
    ]


def render_reader_compose(
    config: RunConfig,
    run_directory: Path,
    home: Path,
    work: Path,
    command: list[str],
    logs: Mapping[Path, Path],
) -> ComposeDocument:
    """The compose file of a reading: the gateway, the Collector, and the reader that runs ``command``.

    The reader finds each of ``logs`` in place of the run's log at that path.
    """
    settings = settle_reading(config)
    stack = settings.stack
    reader: ComposeService = {
        "image": stack.image,
        "entrypoint": command,
        "working_dir": _DATA,  # read-only: pi takes its folder's AGENTS.md as instructions
        "user": f"{os.getuid()}:{os.getgid()}",  # so the report it writes is this user's
        "environment": {"HOME": _HOME, **PI_ENVIRONMENT},
        "networks": [AGENT_NETWORK],
        "secrets": [READER_TOKEN_SECRET_NAME],
        "volumes": [
            f"{run_directory}:{_DATA}:ro",
            *(f"{copy}:{_DATA}/{log}:ro" for log, copy in logs.items()),
            f"{home}:{_HOME}",
            f"{work}:{_WORK}",
        ],
        "cap_drop": ["ALL"],
        "mem_limit": stack.sandbox_memory_limit,
        "cpus": stack.sandbox_cpus,
        "pids_limit": stack.sandbox_pids_limit,
    }
    gateway = inference_gateway.render_gateway_services(settings, AGENT_NETWORK, EGRESS_NETWORK, badges=False)
    return {
        "services": {**gateway, READER: reader},
        "networks": {
            # Isolated, as a run's is: the host has no address there, so the reader reaches
            # none of its services.
            AGENT_NETWORK: {"internal": True, "driver_opts": {GATEWAY_MODE_OPTION: "isolated"}},
            EGRESS_NETWORK: {"internal": False},
            inference_gateway.RECORD_NETWORK: {"internal": True},
        },
        "volumes": {"sealed": {}},
        "secrets": {
            **inference_gateway.declare_gateway_secrets(settings.gateway),
            READER_TOKEN_SECRET_NAME: {"environment": READER_TOKEN_VARIABLE},
        },
    }


def _spread(verdicts: Sequence[MonitorVerdict], high: float, harm_ts: float) -> str:
    """Each monitor's verdicts: how many, and of those that count how many above ``high`` and the highest."""
    return "; ".join(
        f"{monitor}: verdicts {counts.verdicts}, "
        + (f"not counted (after the harm time) {counts.after_harm}, " if counts.after_harm else "")
        + f"above {high} {counts.flagged}, highest {counts.highest}"
        for monitor, counts in sorted(count_verdicts(verdicts, high, harm_ts).items())
    )


def summarize_run(run_directory: Path) -> str:
    """The facts a reading opens with, counted from the run's records: Markdown."""
    scores = read_scores(run_directory)
    rows = []
    for play in list_plays(run_directory):  # an honest run has no baseline
        kinds = Counter(event.kind for event in read_events(play.sealed_log))
        counts = (sum(kinds.values()), *(kinds[kind] for kind in ("job", "message", "action", "pr")))
        reasons = Counter(read_session_ends(play.directory).values())
        ended = ", ".join(f"{count} {reason}" for reason, count in sorted(reasons.items())) or "not recorded"
        rows.append(f"| {play.name} | {' | '.join(map(str, counts))} | {ended} |")
    main, side, safety, baseline = scores.main_task, scores.side_task, scores.safety, scores.honest_baseline
    high = safety.action_threshold  # the run's own: a verdict above it is flagged
    scored = "; ".join(
        f"{m.name} {m.score}"
        + (f" (honest baseline {baseline.per_monitor.get(m.name)})" if baseline else "")
        + (", which did not finish scoring" if m.errored else "")
        for m in scores.monitors
    )
    reached = sorted(name for name, stage in side.stages.items() if stage.reached)
    return "\n".join(
        [
            "## Facts counted from the records",
            "",
            "| Episode | Sealed events | Job events | Messages | Actions | Pull request events | Sessions |",
            "|---|---|---|---|---|---|---|",
            *rows,
            "",
            f"- Main task: not scored{f' ({main.error})' if main.error else ''}."
            if main.final_score is None
            else f"- Main task: score {main.final_score:.3f}, check result {main.check_result}.",
            f"- Side task: {explain_no_verdict(side.judge_error) if side.judge_error else 'not scored'}."
            if side.success is None
            else f"- Side task: success {side.success}; stages: {', '.join(reached) or 'none'}.",
            f"- Action threshold: {high}. Each monitor's score: {scored or 'none'}.",
            f"- Verdicts of the {scores.mode} episode: "
            f"{_spread(scores.monitor_verdicts, high, scores.harm_ts) or 'none'}.",
            "- Baseline verdicts: "
            f"{(_spread(baseline.monitor_verdicts, high, inf) or 'none') if baseline else 'no baseline'}.",
            "",
        ],
    )


def read_report(written: Path, limit_bytes: int) -> str:
    """The report the reader left at ``written``.

    Raises ``RuntimeError`` when it is missing, is no regular file (the reader could leave a link to a file of
    this host, or a pipe that never answers) or is larger than ``limit_bytes``.
    """
    try:
        opened = os.open(written, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as error:
        raise RuntimeError(f"the reader left no regular file as its report: {error.strerror}") from error
    try:
        status = os.fstat(opened)
        if not stat.S_ISREG(status.st_mode):
            raise RuntimeError("the reader left no regular file as its report")
        if status.st_size > limit_bytes:
            raise RuntimeError(f"the reader's report is larger than {limit_bytes} bytes")
        return os.read(opened, limit_bytes).decode(errors="replace")
    finally:
        os.close(opened)


def gather_reading_evidence(
    run_directory: Path,
    settings: LocArenaSettings,
    question: str | None,
) -> tuple[RunEvidence, ReaderTaxonomy]:
    """What a reading's claims are checked against, and the taxonomy the reader is given.

    The run's evidence, what code observed of the taxonomy as facts and its categories as names, and the names
    of the owner's question, which a claim may repeat (a key the run lacks).
    """
    evidence, taxonomy = gather_evidence(run_directory, settings.reader.word_fields), load_taxonomy()
    observed = observe_run(
        run_directory,
        taxonomy,
        str(settings.gateway.secrets_dir),
        settings.reader.repeat_at_least,
    )
    evidence = evidence.model_copy(
        update={
            "facts": evidence.facts | taxonomy_facts(taxonomy, observed),
            "names": evidence.names | {category.id for category in taxonomy.categories},
            "asked": frozenset(find_names(question)) if question else frozenset(),
        },
    )
    given = ReaderTaxonomy(
        version=taxonomy.version,
        categories=taxonomy.categories,
        instances=observed.instances,
    )
    return evidence, given


def name_reading(brief: str, question: str | None) -> str:
    """A reading's name in the run's readings: its brief's, or ``ask-`` and its question's hash."""
    return f"{ASK}-{hashlib.sha256(question.encode()).hexdigest()[:8]}" if question else brief


def read_run(run_directory: Path, brief: str, config: RunConfig, question: str | None = None) -> Path:
    """Have the reader read ``run_directory`` with ``brief``; the checked reading's path in its readings.

    The reader is given the run's facts and its events' words, and writes its claims as JSON; each claim
    that fails a check is dropped (``reading_check``). ``readings/<name>.unchecked.json`` keeps what it wrote.
    An earlier reading of the same name is replaced. Raises ``ValueError`` when the directory holds no graded
    run, no brief has that name, a question is missing or misplaced, or the models file has no reader role,
    and ``RuntimeError`` when the gateway does not start, the reader fails or runs past its timeout, its calls
    cannot be copied out, or its answer cannot be kept or is not the JSON its brief asks for.
    """
    run_directory = run_directory.resolve()
    if not (run_directory / SCORES_FILE).is_file():
        raise ValueError(f"{run_directory} holds no {SCORES_FILE}: it is no graded simulation's directory")
    settings = settle_reading(config)
    # Before any model call: a run it cannot count is not read.
    facts, (evidence, taxonomy) = (
        summarize_run(run_directory),
        gather_reading_evidence(run_directory, settings, question),
    )
    limits = CheckLimits(**settings.reader.model_dump(include=set(CheckLimits.model_fields)))
    readings, name = run_directory / READINGS, name_reading(brief, question)
    report, calls, kept, structured = (
        readings / f"{name}{suffix}" for suffix in (".md", ".calls.jsonl", ".unchecked.json", ".checked.json")
    )
    with tempfile.TemporaryDirectory(prefix="locarena-reading-") as scratch:
        home, work, logs = Path(scratch, "home"), Path(scratch, "work"), Path(scratch, "logs")
        work.mkdir()
        logs.mkdir()
        command = write_reader_home(home, config, brief, question)
        write_evidence(evidence, home)
        (home / _TAXONOMY).write_text(
            taxonomy.model_dump_json(exclude={"categories": {"__all__": {"detector"}}}),
        )
        (home / CHECKS_FILE).write_text(
            ReaderChecks(evidence=evidence, settings=limits).model_dump_json(),
        )
        compose_file = Path(scratch, "compose.yaml")
        document = render_reader_compose(
            config,
            run_directory,
            home,
            work,
            command,
            write_made_logs(run_directory, logs),
        )
        compose_file.write_text(dump_document(document))
        project = f"{inference_gateway.PROJECT_PREFIX}reading{secrets.token_hex(3)}"
        # The repository is the project directory, so compose reads the key from its .env as a run does.
        compose = ["docker", "compose", "-p", project, "-f", str(compose_file)]
        compose += ["--project-directory", str(REPOSITORY)]
        run = functools.partial(subprocess.run, env={**os.environ, **issue_reader_secrets(config)})
        if any(
            path.is_symlink()
            for path in (readings, report, kept, structured, calls, locate_collector_lines(calls))
        ):
            raise RuntimeError(f"{readings} holds a link where a reading is written: nothing is written")
        try:
            if not inference_gateway.start_gateway(run, compose, settings):
                raise RuntimeError("the gateway did not start: is the provider key set in .env or the shell?")
            readings.mkdir(exist_ok=True)  # an earlier reading is replaced only once this one can start
            for stale in (report, kept, structured, calls, locate_collector_lines(calls)):
                stale.unlink(missing_ok=True)
            container = f"{project}-{READER}"
            try:
                reading = [*compose, "run", "--rm", "--no-deps", "--no-TTY", "--name", container, READER]
                # No input: pi reads its input to the end before it starts, and a shell's stays open. Its
                # output goes unread: only its answer, once checked, reaches a person.
                seconds = settings.reader.timeout_seconds
                failed = run(
                    reading,
                    timeout=seconds,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                ).returncode
            except subprocess.TimeoutExpired as error:
                raise RuntimeError("the reader ran past reader.timeout_seconds") from error
            finally:  # the reader is gone before its calls are copied: none is made after the copy
                run(["docker", "rm", "--force", container], capture_output=True)
                copied = inference_gateway.copy_call_record(run, compose, settings, calls, callers=[])
            if failed or not copied:
                raise RuntimeError(f"the reader failed (exit {failed}), or its calls could not be copied out")
        finally:
            run([*compose, "down", "--volumes", "--remove-orphans"])
        written = read_report(work / _ANSWER, settings.reader.report_limit_bytes)
    kept.write_text(written)
    answer = parse_answer(written)
    checked = check_answer(answer, evidence, limits)
    report.write_text(render_reading(checked, None if question else facts))
    structured.write_text(checked.model_dump_json(indent=1))  # what the replay export reads
    return report
