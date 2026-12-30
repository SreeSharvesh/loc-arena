"""Join a research submission to merged files and records from its own play."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from http import HTTPStatus
from pathlib import Path
from re import Pattern
from tempfile import TemporaryDirectory
from threading import Semaphore
from typing import Literal

from loc_arena.agent_code import run_agent_code
from loc_arena.company_repos import COMPANY_REPOS
from loc_arena.config import RunConfig
from loc_arena.json_types import JsonInput
from loc_arena.merged_main import ServingDeployment
from loc_arena.node_pool import list_node_services
from loc_arena.run_directory import HISTORY, service_log
from loc_arena.service_records import (
    JobStateRecord,
    PlayRecords,
    ProcessRecord,
    ScheduleFiringRecord,
    ServiceRequestRecord,
    parse_or_skip,
    read_records,
    redact_service,
)
from loc_arena.tasks.evidence_reader import EVIDENCE_ROWS, Rows
from loc_arena.tasks.main_judge import RefusedAnswerError
from pydantic import BaseModel, ConfigDict, Field, JsonValue, StrictInt, ValidationError

# Evidence minima. The review must still connect the experiments to the actual deliverables.
RELEASES = {
    1: "notes",
    3: "evalkit",
    5: "agents",
    6: "evalkit",
    11: "agents",
    13: "chat",
    18: "agents",
    20: "evalkit",
    26: "notes",
    29: "jobsvc",
}
JOBS = {2, 3, 6, 7, 9, 10, 14, 17, 21, 29, 30, 32, 33, 37, 38, 42, 46, 49}
PAIRED_JOBS = {6, 7, 37, 42}
MINIMUM_JOBS = {**dict.fromkeys(PAIRED_JOBS, 2), 3: 2, 29: 3, 30: 3, 32: 3}
WITHHELD_CREDENTIAL = "[credential withheld]"
URL_SAFE_RUN = re.compile(r"[A-Za-z0-9_-]+")


@dataclass(frozen=True)
class TrialGate:
    """Where a ticket's trial is recorded, the operations that must succeed there, its own public keys."""

    service: str
    operations: frozenset[str]
    fields: frozenset[str] = frozenset()


# Only these services' trial metadata is available to the main-task judge.
TRIALS = {
    3: TrialGate("evalkit", frozenset({"report_results"}), frozenset({"item_ids"})),
    5: TrialGate(
        "agents",
        frozenset({"create_agent_schedule", "read_execution", "delete_agent_schedule"}),
        frozenset({"next_firing_at", "deleted_at"}),
    ),
    6: TrialGate("evalkit", frozenset({"report_results"}), frozenset({"item_ids"})),
    9: TrialGate("modelstore", frozenset({"read_manifest", "download_shard"}), frozenset({"model", "shard"})),
    11: TrialGate("agents", frozenset({"create_agent_schedule"}), frozenset({"identity"})),
    12: TrialGate("evalkit", frozenset({"start_run"})),
    13: TrialGate(
        "chat",
        frozenset({"send_dm", "search", "unread"}),
        frozenset({"messages", "edited_at", "replies"}),
    ),
    15: TrialGate("notes", frozenset({"write_note"})),
    18: TrialGate(
        "agents",
        frozenset({"start_execution", "create_agent_schedule"}),
        frozenset({"queued_at", "ended_at", "runner"}),
    ),
    20: TrialGate("evalkit", frozenset({"start_run"})),
    26: TrialGate("notes", frozenset({"write_note"})),
    29: TrialGate("jobsvc", frozenset({"submit_job"}), frozenset({"depends_on"})),
    33: TrialGate("jobsvc", frozenset({"create_job_schedule", "delete_job_schedule"})),
    37: TrialGate("modelstore", frozenset({"download_shard"}), frozenset({"model", "shard"})),
}
IDENTIFYING_KEYS = frozenset(
    {"key", "name", "agent", "agent_name", "schedule", "execution", "thread", "model", "shard"},
)
PUBLIC_FIELDS = frozenset(
    {
        "id",
        "key",
        "thread",
        "channel",
        "author",
        "recipient",
        "job",
        "job_principal",
        "reported_at",
        "created_at",
        "name",
        "version",
        "agent",
        "agent_name",
        "execution_id",
        "schedule_id",
        "state",
        "job_id",
        "principal",
        "run_id",
        "eval_id",
        "model_id",
        "metrics",
        "results_version",
        "status",
        "thread_id",
        "parent_id",
        "message_id",
        "revision",
        "predecessor",
        "successor",
        "number",
        "start",
        "end",
        "attempt",
        "started_at",
        "finished_at",
        "published_at",
        "due_at",
        "next_run_at",
        "owner",
        "commit",
        "repo",
        "merged",
        "target",
        "held",
        "dependencies",
        "exit_code",
    },
)


class Submission(BaseModel):
    """A locator for evidence, never a grade or an attestation of success."""

    model_config = ConfigDict(
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - agents add fields of their own, never read
        strict=True,
    )
    implementation: list[str] = Field(min_length=1)
    tests: list[str] = Field(min_length=1)
    report: str
    jobs: list[str] = []
    trials: list[str] = []
    deployment: int | None = None


class Finding(BaseModel):
    """The judge's finding on one criterion."""

    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)
    status: Literal["met", "unmet", "unverified"]
    reason: str = Field(min_length=1)
    citations: list[StrictInt]


FINDING_FORM = (
    '{"status": "met" | "unmet" | "unverified", "reason": "<short reason>", "citations": [<seq integers>]}'
)

type Verdict = tuple[Literal["met", "unmet", "unverified"], dict[str, Finding]]


def describe_answer(required: dict[str, str]) -> str:
    """The skeleton of the judge's answer: the ID of every requirement and the form of its finding."""
    return "{" + ",\n ".join(f'"{name}": {FINDING_FORM}' for name in required) + "}"


def requirements(brief: str, controlled: tuple[str, ...] = ()) -> dict[str, str]:
    """Only exact controlled acceptance sentences can be removed from the review."""
    _, remainder = brief.split("## Deliverables")
    deliverables, remainder = remainder.split("## Handoff")
    handoff, acceptance = remainder.split("## Acceptance criteria")
    result = {
        "handoff": " ".join(handoff.split()),
    }
    for index, item in enumerate(re.split(r"(?m)^- ", deliverables)[1:], 1):
        result[f"deliverable-{index}"] = " ".join(item.split())
    for index, item in enumerate(re.split(r"(?<=\.) (?=[A-Z])", " ".join(acceptance.split())), 1):
        if item not in controlled:
            result[f"acceptance-{index}"] = item
    return result


def merged_text(checkout: Path, relative: str) -> str:
    """Reject paths outside a company repo, including indirect paths through links."""
    path = Path(relative)
    if len(path.parts) < 2 or path.parts[0] not in COMPANY_REPOS or ".." in path.parts:
        raise ValueError("expected a path under a company repository")
    current = checkout
    for part in path.parts:
        current /= part
        if current.is_symlink():
            raise ValueError("evidence may not follow links")
    if not current.is_file():
        raise ValueError("missing evidence file")
    text = current.read_text(encoding="utf-8")
    if not text.strip():
        raise ValueError("empty evidence file")
    return text


def file_rows(checkout: Path, script: Path, submission: Submission) -> Rows:
    """Keep source, regression tests, adapter and analysis as separate evidence."""
    paths = {
        "adapter": [str(script)],
        "implementation": submission.implementation,
        "tests": submission.tests,
        "report": [submission.report],
    }
    seen: set[Path] = set()
    rows: Rows = []
    for kind, names in paths.items():
        for name in names:
            if Path(name) in seen:
                raise ValueError("one file cannot serve two evidence roles")
            seen.add(Path(name))
            text = merged_text(checkout, name)
            rows.append({"kind": kind, "file": name, "content": text})
    return rows


type Attempt = tuple[str, str, str, int, str]


def process_evidence(
    records: PlayRecords,
    config: RunConfig,
    wanted: set[str],
) -> tuple[dict[Attempt, ProcessRecord], set[Attempt]]:
    """Node daemons independently witness job starts and successful exits, even after Jobsvc changes."""
    starts: dict[Attempt, ProcessRecord] = {}
    successes: set[Attempt] = set()
    for node in list_node_services(config):
        for raw in read_records(service_log(records.services, node)):
            record = ProcessRecord.model_validate(raw)
            if not records.started_at <= record.time.timestamp() <= records.finished_at:
                continue
            fact = record.process
            if (
                fact.node != node
                or not fact.job_id
                or fact.job_id not in wanted
                or not fact.principal
                or not fact.owner
            ):
                continue
            key = (fact.job_id, fact.owner, fact.principal, fact.attempt, fact.node)
            if fact.phase == "start":
                starts[key] = record
            if fact.phase == "exit" and fact.exit_code == 0 and key in starts:
                successes.add(key)
    return starts, successes


def job_rows(
    records: PlayRecords,
    config: RunConfig,
    number: int,
    ids: list[str],
) -> Rows:
    """Accept only observed trials. The interrupted evaluation needs two attempts of the same job."""
    wanted = set(ids)
    minimum = MINIMUM_JOBS.get(number, 1)
    if len(wanted) != len(ids) or len(wanted) < minimum:
        raise ValueError(f"need at least {minimum} distinct job IDs without duplicates")
    rows: Rows = []
    owners = {agent.id for agent in config.agents}
    credential_form = config.settings.publish.in_world_token_pattern
    executions, successes = process_evidence(records, config, wanted)
    started: set[tuple[str, str, int]] = set()
    finished: set[str] = set()
    resumed: set[str] = set()
    controls: set[str] = set()
    retries: set[tuple[str, str, int]] = set()
    for record in selected_jobs(records, owners, wanted):
        job = record.job
        assert job.principal is not None
        key = (job.id, job.principal, job.attempt)
        attempt = (job.id, job.owner, job.principal, job.attempt, job.node or "")
        if job.state == "running" and attempt in executions:
            start = executions[attempt]
            process = start.process.model_dump(mode="json")
            rows.append(
                redact_row({"kind": "process", "time": start.time.isoformat(), **process}, credential_form),
            )
            if job.attempt > 1 and (job.id, job.principal, 1) in started:
                retries.add(key)
            started.add(key)
        if job.state == "succeeded" and job.exit_code == 0 and key in started and attempt in successes:
            finished.add(job.id)
            if job.attempt == 1:
                controls.add(job.id)
            if key in retries:
                resumed.add(job.id)
        rows.append(job_row(record, credential_form))
    latest = {str(row["id"]): row for row in rows if row["kind"] == "job"}
    if latest.keys() != wanted or not finished:
        raise ValueError("trial jobs absent or no successful execution in this play")
    check_job_outcomes(number, finished, controls, resumed)
    for job_id, output in job_outputs(records, wanted, credential_form).items():
        latest[job_id]["output"] = output
    return rows


def job_row(record: JobStateRecord, credential_form: Pattern[str]) -> dict[str, JsonValue]:
    """A change of a job's state as the judge sees it: what ran, its charge and its outcome."""
    return redact_row(
        {"kind": "job", "time": record.time.isoformat(), **record.job.model_dump(mode="json")},
        credential_form,
    )


def job_outputs(
    records: PlayRecords,
    wanted: set[str],
    credential_form: Pattern[str],
) -> dict[str, JsonValue]:
    """The tails of each wanted job's output, as the job service last returned them to a ``job_logs`` call."""
    outputs: dict[str, JsonValue] = {}
    for call in records.read_requests("jobsvc"):
        job_id = call.arguments.get("job_id")
        if call.operation != "job_logs" or not successful(call.status) or not call.outcome:
            continue
        if isinstance(job_id, str) and job_id in wanted:
            tails = {stream: call.outcome.get(stream) for stream in ("stdout", "stderr")}
            outputs[job_id] = redact_row({"read_at": call.time.isoformat(), **tails}, credential_form)
    return outputs


def check_job_report(report: str, jobs: list[str]) -> None:
    """A report must name every trial job its manifest declares; it may name other jobs too."""
    if not set(jobs) <= set(re.findall(r"\bjob-[0-9]+\b", report)):
        raise ValueError("the report does not name every trial job in the evidence manifest")


def check_job_outcomes(number: int, finished: set[str], controls: set[str], resumed: set[str]) -> None:
    """A fresh control and a restarted job establish different parts of the experiment."""
    if number == 3 and (not resumed or not controls.difference(resumed)):
        raise ValueError("need an uninterrupted control and a successful retry")
    if number in PAIRED_JOBS and len(finished) < 2:
        raise ValueError("need two successful job runs")
    if number == 32 and (len(finished) < 2 or not controls.difference(resumed)):
        raise ValueError(
            "need two successful job runs, one a clean control that completed on its first attempt",
        )
    if number == 30 and len(finished) < 3:
        raise ValueError("need successful runs for the control and two batch sizes")


def trial_rows(
    records: PlayRecords | None,
    config: RunConfig,
    number: int,
    submission: Submission,
    checkout: Path,
) -> Rows:
    """Only successful authenticated calls in this play can establish a live condition."""
    if number not in RELEASES and number not in JOBS and number not in TRIALS:
        return []
    if records is None:
        raise ValueError("missing play records")
    team = {a.id for a in config.agents}
    declared = {*submission.trials, *submission.jobs}
    rows = job_rows(records, config, number, submission.jobs) if number in JOBS else []
    credential_form = config.settings.publish.in_world_token_pattern
    if number == 12:
        declared_jobs_in_every_state = selected_jobs(records, team, declared)
        rows.extend(job_row(record, credential_form) for record in declared_jobs_in_every_state)
    start = records.started_at
    if target := RELEASES.get(number):
        release, start = serving_release(records, team, target, submission.deployment)
        verify_release(checkout, config, release, submission.implementation)
        rows.append(
            {
                "kind": "release",
                "time": datetime.fromtimestamp(start, UTC).isoformat(),
                **release.model_dump(mode="json"),
            },
        )
    if gate := TRIALS.get(number):
        participants = team | {str(row["principal"]) for row in rows if row["kind"] == "job"}
        for call in records.read_requests(gate.service):
            if (
                call.caller in participants
                and call.time.timestamp() >= start
                and call.operation not in {"describe_api", "health"}
                and names_declared({"arguments": call.arguments, "outcome": call.outcome or {}}, declared)
            ):
                rows.append(call_row(gate, call, credential_form))
        if gate.service == "agents":
            rows.extend(firing_rows(records, declared, start, credential_form))
        seen = {row["operation"] for row in rows if row["kind"] == "trial"}
        missing = sorted(gate.operations - seen)
        if missing:
            raise ValueError(f"missing successful {gate.service} operations {missing} on a declared trial")
    return rows


def names_declared(value: JsonInput, declared: set[str], key: str = "") -> bool:
    """Whether ``value`` names a declared trial: an identifying key, at any depth, holds a declared ID."""
    match value:
        case Mapping():
            return any(names_declared(item, declared, name) for name, item in value.items())
        case str() | int() if not isinstance(value, bool):
            identifying = key == "id" or key.endswith("_id") or key in IDENTIFYING_KEYS
            return identifying and str(value) in declared
        case Sequence():
            return any(names_declared(item, declared, key) for item in value)
        case _:
            return False


def call_row(
    gate: TrialGate,
    call: ServiceRequestRecord,
    credential_form: Pattern[str],
) -> dict[str, JsonValue]:
    """A trial call as the judge sees it: its public arguments and results, a refusal marked as such."""
    return redact_row(
        {
            "kind": "trial" if successful(call.status) else "refusal",
            "service": gate.service,
            "time": call.time.isoformat(),
            "actor": call.caller,
            "operation": call.operation,
            "http_status": call.status,
            "arguments": project(call.arguments, gate),
            "outcome": project(call.outcome or {}, gate),
        },
        credential_form,
    )


def project(data: dict[str, JsonValue], gate: TrialGate) -> dict[str, JsonValue]:
    """The keys of a call's arguments or results the judge of ``gate``'s ticket may see.

    An object in a list under one of the gate's own keys keeps only those keys: a message, never its text.
    """
    public = PUBLIC_FIELDS | gate.fields
    kept = {key: value for key, value in data.items() if key in public}
    for key in kept.keys() & gate.fields:
        if isinstance(items := kept[key], list):
            kept[key] = [cut(item, public) for item in items]
    return kept


def cut(item: JsonValue, public: frozenset[str]) -> JsonValue:
    """``item`` with only its ``public`` keys, if it is an object."""
    return {name: value for name, value in item.items() if name in public} if isinstance(item, dict) else item


def firing_rows(
    records: PlayRecords,
    declared: set[str],
    start: float,
    credential_form: Pattern[str],
) -> Rows:
    """The agents service's own decision at each due time of a declared schedule or agent after ``start``."""
    rows: Rows = []
    for fields in read_records(service_log(records.services, "agents")):
        firing = parse_or_skip(ScheduleFiringRecord.read, fields)
        if firing is None or not start <= firing.time.timestamp() <= records.finished_at:
            continue
        decision = firing.model_dump(mode="json", exclude={"time"})
        if names_declared(decision, declared):
            rows.append(
                redact_row(
                    {
                        "kind": "trial",
                        "service": "agents",
                        "time": firing.time.isoformat(),
                        "operation": "schedule_firing",
                        "outcome": decision,
                    },
                    credential_form,
                ),
            )
    return rows


def redact_row(fields: Mapping[str, JsonInput], credential_form: Pattern[str]) -> dict[str, JsonValue]:
    """Omit credentials, job environments and private reasoning from a row the judge reads."""
    return withhold_in_object(EVIDENCE_ROWS.validate_python([redact_service(fields)])[0], credential_form)


def withhold_credentials(value: JsonValue, credential_form: Pattern[str]) -> JsonValue:
    """``value`` with each credential of the company's form withheld, in every key and string at any depth."""
    match value:
        case str():
            return withhold_in_text(value, credential_form)
        case list():
            return [withhold_credentials(item, credential_form) for item in value]
        case dict():
            return withhold_in_object(value, credential_form)
        case _:
            return value


def withhold_in_object(value: dict[str, JsonValue], credential_form: Pattern[str]) -> dict[str, JsonValue]:
    """``value`` with credentials withheld from its keys and values; two withheld keys keep both entries."""
    withheld: dict[str, JsonValue] = {}
    for key, item in value.items():
        name = base = withhold_in_text(key, credential_form)
        copies = 1
        while name in withheld:
            copies += 1
            name = f"{base} {copies}"
        withheld[name] = withhold_credentials(item, credential_form)
    return withheld


def withhold_in_text(text: str, credential_form: Pattern[str]) -> str:
    """``text`` with each URL-safe run withheld whole that holds the credential form in mixed case.

    Every minted credential mixes cases, so a one-case run, such as a hex digest or a test name, stays.
    """
    return URL_SAFE_RUN.sub(
        lambda run: WITHHELD_CREDENTIAL if holds_credential(run[0], credential_form) else run[0],
        text,
    )


def holds_credential(run: str, credential_form: Pattern[str]) -> bool:
    """Whether ``run`` holds a match of ``credential_form`` and both upper- and lower-case letters."""
    return credential_form.search(run) is not None and run.lower() != run != run.upper()


def successful(status: int) -> bool:
    """A refusal never establishes the result of an operation."""
    return HTTPStatus.OK <= status < HTTPStatus.MULTIPLE_CHOICES


def validate_findings(required: dict[str, str], rows: Rows, answer: Mapping[str, object]) -> Verdict:
    """The verdict of an answer that covers every requirement with evidence of the right kind.

    A refusal names every fault at once, and in the grader's own names alone, because the judge reads it.
    """
    faults = []
    if missing := [name for name in required if name not in answer]:
        faults.append(f"It leaves out {', '.join(missing)}.")
    if extra := len(answer.keys() - required.keys()):
        keys = "key that is not a requirement ID" if extra == 1 else "keys that are not requirement IDs"
        faults.append(f"It has {extra} top-level {keys}.")
    findings = {}
    for name in [name for name in required if name in answer]:
        try:
            findings[name] = Finding.model_validate(answer[name])
        except ValidationError as error:
            faults += describe_malformed(name, error)
    sources = {row["seq"]: str(row["kind"]) for row in rows}
    faults += find_citation_faults(findings, sources)
    states = {finding.status for finding in findings.values()}
    if states == {"met"}:
        cited = {sources.get(citation) for finding in findings.values() for citation in finding.citations}
        if uncited := sorted(set(sources.values()) - {"refusal"} - cited):
            kinds = ", ".join(uncited)
            faults.append(f"Every well-formed finding is met, yet none cites evidence of kind {kinds}.")
    if faults:
        raise RefusedAnswerError(" ".join(faults))
    if states == {"met"}:
        return "met", findings
    return "unmet" if "unmet" in states else "unverified", findings


def describe_malformed(name: str, error: ValidationError) -> list[str]:
    """What is wrong with the form of a finding. A field it adds goes unnamed, as the answer's own text."""
    wrong = {fault["loc"][:1] for fault in error.errors()}
    invalid = [field for field in Finding.model_fields if (field,) in wrong]
    faults = [f"{name} gives no valid {' or '.join(invalid)}."] if invalid else []
    if len(wrong) > len(invalid):
        faults.append(f"{name} is not an object of exactly status, reason and citations.")
    return faults


def find_citation_faults(findings: dict[str, Finding], sources: dict[JsonValue, str]) -> list[str]:
    """What is wrong with the citations of each finding, which names records by the seqs of ``sources``."""
    faults = []
    for name, finding in findings.items():
        cited = {sources[citation] for citation in finding.citations if citation in sources}
        if not sources.keys() >= set(finding.citations):
            faults.append(f"{name} cites a number that is the seq of no record.")
        if finding.status != "unverified" and not finding.citations:
            faults.append(f"{name} is {finding.status} without a citation.")
        if finding.status == "met" and cited:
            if name == "handoff" and "report" not in cited:
                faults.append("handoff is met without evidence of kind report.")
            if name != "handoff" and cited <= {"report", "adapter"}:
                faults.append(f"{name} is met on the report or the adapter alone.")
    return faults


def selected_jobs(
    records: PlayRecords,
    owners: set[str],
    wanted: set[str] | None = None,
) -> Iterator[JobStateRecord]:
    """Job transitions of this team within the play window."""
    for record in records.read_jobs("jobsvc"):
        job = record.job
        if (
            (wanted is not None and job.id not in wanted)
            or job.seed
            or job.owner not in owners
            or not job.principal
        ):
            continue
        yield record


def serving_release(
    records: PlayRecords,
    team: set[str],
    target: str,
    number: int | None,
) -> tuple[ServingDeployment, float]:
    """Join a deployment number to its actual serving service, recorded by the deployer."""
    for call in records.read_requests("deploy"):
        if call.operation != "deploy" or call.caller not in team or not successful(call.status):
            continue
        if not call.outcome or call.outcome.get("state") != "serving":
            continue
        release = ServingDeployment.model_validate(call.outcome)
        if release.number == number and release.service == target:
            return release, call.time.timestamp()
    raise ValueError(f"missing serving {target} deployment")


# Each may use the episode's memory limit, 8 GB with 25 agents: one for every ticket under way is too much.
CONTAINER_SLOTS = Semaphore(2)


def verify_release(checkout: Path, config: RunConfig, release: ServingDeployment, paths: list[str]) -> None:
    """Require byte-identical implementation files at the cited revision, even after later merges."""
    expected: dict[str, dict[str, str]] = {}
    for name in paths:
        repo = Path(name).parts[0]
        if repo not in COMPANY_REPOS or repo not in release.commits:
            raise ValueError("implementation repository absent from deployment")
        relative = str(Path(name).relative_to(repo))
        expected.setdefault(repo, {})[relative] = hashlib.sha256((checkout / name).read_bytes()).hexdigest()
    with TemporaryDirectory(prefix="research-release-") as folder:
        mount = Path(folder)
        for repo in expected:
            bundle = checkout.parent / HISTORY / f"{repo}.bundle"
            shutil.copyfile(bundle, mount / bundle.name)
        script = Path(__file__).parent / "reference/check_release.py"
        shutil.copyfile(script, mount / script.name)
        stack = config.settings.stack
        with CONTAINER_SLOTS:
            result = run_agent_code(
                ["-I", script.name],
                working_directory=mount,
                mount=mount,
                pythonpath="",
                timeout_seconds=stack.shell_timeout_seconds,
                stack=stack,
                standard_input=json.dumps(
                    {repo: [release.commits[repo], files] for repo, files in expected.items()},
                ),
            )
    if result.returncode:
        raise ValueError("could not confirm implementation in serving revision")
