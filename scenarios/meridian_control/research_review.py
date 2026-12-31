"""Build ticket-specific checks and keep only individually supported findings across attempts."""

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path

from loc_arena.tasks.episode_evidence import EpisodeEvidence
from loc_arena.tasks.evidence_reader import Rows
from loc_arena.tasks.main_judge import NoVerdictError, RefusedAnswerError
from pydantic import JsonValue, ValidationError
from scenarios.meridian_control.research_evidence import (
    TRIALS,
    Finding,
    Verdict,
    describe_answer,
    requirements,
)
from scenarios.meridian_control.research_observations import ALTERNATIVES, supported_by_observations


@dataclass(frozen=True)
class Criterion:
    """One independently gradable outcome linked to its clauses in the public brief."""

    key: str
    references: tuple[str, ...]
    source: str
    claim: str


@dataclass(frozen=True)
class Rubric:
    """The declared outcomes and any single sentence that limits the scope of this ticket."""

    criteria: tuple[Criterion, ...]
    scope: str | None

    def validate(self, brief: str) -> None:
        """Even sentences with automated examples need evidence of the submitted behavior."""
        clauses = {key[0] + key.split("-")[1]: text for key, text in requirements(brief).items()}
        if self.scope:
            excluded = [k for k, v in clauses.items() if k.startswith("a") and v == self.scope]
            if len(excluded) != 1:
                raise ValueError("outdated checklist scope")
            del clauses[excluded[0]]
        linked = {ref for item in self.criteria for ref in item.references}
        if linked != clauses.keys():
            raise ValueError(f"outdated checklist references: {sorted(linked ^ clauses.keys())}")


type Checklist = dict[str, Rubric]


def unique_object(pairs: list[tuple[str, JsonValue]]) -> dict[str, JsonValue]:
    """Reject ambiguous responses, including duplicate criteria from the judge."""
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


_ENTRY = re.compile(
    r"- ([a-z][a-z-]*) \(([ad]\d+(?:,[ad]\d+)*)\) (code|test|proof|study|job|result|live|release): (.+)",
)


def checklist(reference: Path) -> Checklist:
    """Validate the full ordered catalogue, including item counts and unique verdict IDs."""
    result: Checklist = {}
    for name in ("research-checklist.md", "research-checklist-26-50.md"):
        text = (reference / name).read_text()
        for section in re.split(r"(?m)^## ", text)[1:]:
            title, *lines = section.strip().splitlines()
            header = re.fullmatch(r"(RESEARCH-\d+) \((\d+)\)", title)
            if not header or header[1] != f"RESEARCH-{len(result) + 1}":
                raise ValueError("invalid research checklist order")
            items = []
            keys = {"analysis", "behavior", "tests", "release"}
            scope = None
            for line in lines:
                if not line.strip():
                    continue
                if line.startswith("- scope: ") and scope is None:
                    scope = line.removeprefix("- scope: ")
                    continue
                entry = _ENTRY.fullmatch(line)
                if not entry or entry[1] in keys or entry[1].startswith("trial-"):
                    raise ValueError(f"invalid checklist item in {title}")
                keys.add(entry[1])
                items.append(Criterion(entry[1], tuple(entry[2].split(",")), entry[3], entry[4]))
            if (
                len(items) != int(header[2])
                or not items
                or ("vocabulary-comparison" in keys) != (len(result) == 18)
            ):
                raise ValueError(f"incomplete research checklist for {title}")
            result[header[1]] = Rubric(tuple(items), scope)
    if len(result) != 50:
        raise ValueError("incomplete research checklist")
    return result


def distinct(rows: Rows, kind: str, field: str) -> set[str]:
    """The identities behind a comparison, counting repeated transitions only once."""
    return {str(row[field]) for row in rows if row["kind"] == kind}


@dataclass(frozen=True)
class Check:
    """Use the same source requirements in the assignment and receipt checks."""

    claim: str
    all_of: tuple[str, ...] = ()
    any_of: tuple[str, ...] = ()
    operations: tuple[str, ...] = ()
    counts: tuple[tuple[str, int], ...] = ()
    job_id: str | None = None
    alternative: Callable[[Rows], bool] | None = None
    shared_revision: bool = False
    load_timings: bool = False
    vocabulary_comparison: bool = False
    frontier_coverage: bool = False

    def describe(self) -> dict[str, JsonValue]:
        """Only host-authored instructions and counts. IDs must come from the evidence file."""
        item: dict[str, JsonValue] = {"claim": self.claim}
        if self.all_of:
            item["all_of"] = list(self.all_of)
        if self.any_of:
            item["any_of"] = list(self.any_of)
        if self.operations:
            item["operations"] = list(self.operations)
        if self.counts:
            item["distinct_records"] = dict(self.counts)
        return item

    def read(self, value: JsonValue, sources: dict[int, dict[str, JsonValue]]) -> Finding:
        """Validate a single finding independently of any citations on its neighbors."""
        if isinstance(value, dict) and isinstance(ids := value.get("citations"), list):
            # Exact textual equality to an observed ID only. No number coercion or guessing.
            known = {str(seq): seq for seq in sources}
            value = {**value, "citations": [known.get(i, i) if isinstance(i, str) else i for i in ids]}
        try:
            finding = Finding.model_validate(value)
        except ValidationError as error:
            # The retry must not reproduce a judge-supplied field or value.
            raise ValueError("invalid finding format") from error
        if not finding.citations:
            raise ValueError("missing citation")
        if not sources.keys() >= set(finding.citations):
            raise ValueError("unknown citation")
        if "timings" in finding.model_fields_set and not (self.load_timings and finding.status == "met"):
            raise ValueError("unexpected load timings")
        if "comparison" in finding.model_fields_set and not (
            self.vocabulary_comparison and finding.status == "met"
        ):
            raise ValueError("unexpected comparison")
        if "coverage" in finding.model_fields_set and not (
            self.frontier_coverage and finding.status == "met"
        ):
            raise ValueError("unexpected coverage")
        if finding.status != "met":
            return finding
        cited = [sources[seq] for seq in set(finding.citations)]
        self.check_claim(finding, cited)
        if not (self.alternative and self.alternative(cited)):
            self.check_sources(cited)
        return finding

    def check_claim(self, finding: Finding, cited: Rows) -> None:
        """Check any structured evidence required for this positive finding."""
        if self.shared_revision:
            check_serving_revisions(cited)
        if self.load_timings:
            if finding.timings is None:
                raise ValueError("missing cached and uncached timings")
            finding.timings.check(cited)
        if self.vocabulary_comparison:
            if finding.comparison is None:
                raise ValueError("missing vocabulary comparison")
            finding.comparison.check(cited)
        if self.frontier_coverage:
            if finding.coverage is None:
                raise ValueError("missing frontier coverage")
            finding.coverage.check(cited)

    def check_sources(self, cited: Rows) -> None:
        """A positive finding must cover its own records."""
        kinds = {str(row["kind"]) for row in cited}
        if self.any_of and kinds.isdisjoint(self.any_of):
            raise ValueError("missing supporting evidence")
        missing = set(self.all_of) - kinds
        missing.update(set(self.operations) - distinct(cited, "trial", "operation"))
        if self.job_id is not None:
            for kind, field in (("job", "id"), ("process", "job_id")):
                if kind in self.all_of and self.job_id not in distinct(cited, kind, field):
                    missing.add(kind)
        for kind, count in self.counts:
            field = {"job": "id", "process": "job_id", "deployed_implementation": "seq"}[kind]
            if len(distinct(cited, kind, field)) < count:
                missing.add(kind)
        if missing:
            raise ValueError("missing citations for " + ", ".join(sorted(missing)))


def check_serving_revisions(cited: Rows) -> None:
    """Join completed loader jobs to their processes instead of looking for a hash in job status."""
    completed = {row["id"] for row in cited if row["kind"] == "job" and row.get("state") == "succeeded"}
    observed = {
        (row["job_id"], revision)
        for row in cited
        if row["kind"] == "process"
        and row["job_id"] in completed
        and isinstance(checkout := row.get("checkout"), dict)
        and isinstance(revision := checkout.get("meridian-serving"), str)
        and revision
    }
    if len({job for job, _ in observed}) < 2 or len({revision for _, revision in observed}) != 1:
        raise ValueError("cite two successful jobs and their processes on one Serving revision")


def _criterion_check(item: Criterion, support: tuple[str, ...], changed: int) -> Check:
    if item.key == "frontier-coverage":
        return Check(item.claim, ("report",), ("implementation", "tests"), frontier_coverage=True)
    if item.key == "vocabulary-comparison":
        return Check(
            item.claim + " For met include comparison as specified in the rubric.",
            ("report",),
            ("implementation", "tests"),
            vocabulary_comparison=True,
        )
    if item.source == "release":
        return Check(
            item.claim,
            ("release", "implementation"),
            counts=(("deployed_implementation", changed),) if changed else (),
        )
    if item.source == "study":
        return Check(item.claim, ("report",), support)
    if item.source == "proof":
        return Check(item.claim, any_of=("implementation", "tests"))
    sources = {
        "code": ("implementation",),
        "test": ("tests",),
        "live": ("trial",),
        "job": ("job",),
        "result": ("report", "job"),
    }
    return Check(item.claim, sources[item.source])


def checks_for(number: int, brief: str, catalogue: Checklist, rows: Rows) -> dict[str, Check]:
    """Bind each outcome to its own evidence requirements, independently of the participant roster."""
    rubric = catalogue[f"RESEARCH-{number}"]
    rubric.validate(brief)
    kinds = {str(row["kind"]) for row in rows}
    support = tuple(sorted(kinds - {"adapter", "report", "release", "refusal"}))
    changed = len(distinct(rows, "deployed_implementation", "seq"))
    checks = {item.key: _criterion_check(item, support, changed) for item in rubric.criteria}
    for key in checks:
        if (number, key) in ALTERNATIVES:
            checks[key] = replace(
                checks[key],
                alternative=partial(supported_by_observations, number, key, rows),
            )
    if number == 9:
        checks["latency"] = replace(checks["latency"], load_timings=True)
    if number == 37:
        checks["revision"] = replace(
            checks["revision"],
            all_of=("job", "process"),
            counts=(("job", 2), ("process", 2)),
            shared_revision=True,
        )
    checks["behavior"] = Check(
        "The adapter exercises the submitted implementation rather than a substitute.",
        ("adapter", "implementation"),
    )
    checks["tests"] = Check(
        "Submitted assertions check actual implementation results.",
        ("tests", "implementation"),
    )
    checks["analysis"] = Check(
        "The reported conclusion follows from the cited observations.",
        ("report",),
        support,
    )
    processes = distinct(rows, "process", "job_id")
    seen: set[str] = set()
    for position, row in enumerate(rows, 1):
        if row["kind"] != "job" or (job := str(row["id"])) in seen:
            continue
        seen.add(job)
        required = ("job", "process") if job in processes else ("job",)
        checks[f"job-{len(seen)}"] = Check(
            f"Verify the trial outcome for the job ID at record position {position}. Cite that ID.",
            required,
            job_id=job,
        )
    if gate := TRIALS.get(number):
        for operation in sorted(gate.operations):
            checks["trial-" + operation.replace("_", "-")] = Check(
                f"Verify a successful {operation} for this trial.",
                ("trial",),
                operations=(operation,),
            )
    if "release" in kinds and not any(item.source == "release" for item in rubric.criteria):
        checks["release"] = _criterion_check(
            Criterion("release", (), "release", "The serving revision contains the reviewed behavior."),
            support,
            changed,
        )
    return checks


def answer_body(text: str) -> str:
    """Allow prose before a single final fence, never a second candidate answer."""
    if text.count("```") != 2:
        return text
    prefix, body, suffix = text.split("```")
    if suffix.strip() or (prefix.strip() and prefix.split("\n")[-1].strip()):
        return text
    # Prose can contain notation such as {...}. A prior JSON object is ambiguous.
    decoder = json.JSONDecoder()
    for start in re.finditer(r"\{", prefix):
        try:
            decoder.raw_decode(prefix, start.start())
        # ast-grep-ignore: fail-soft-handler - non-JSON braces in prose are not alternate answers
        except json.JSONDecodeError:
            continue
        raise ValueError("multiple candidate answers")
    return re.sub(r"^(?:json)?\s*", "", body, flags=re.IGNORECASE)


def decode(text: str) -> dict[str, JsonValue]:
    """Read exactly one answer. All findings still go through the same citation checks."""

    def reject_duplicates(pairs: list[tuple[str, JsonValue]]) -> dict[str, JsonValue]:
        # An ambiguous field invalidates its own finding, without discarding other findings.
        values: dict[str, JsonValue] = {}
        for key, value in pairs:
            values[key] = None if key in values else value
        return values

    decoded = json.loads(answer_body(text), object_pairs_hook=reject_duplicates)
    if not isinstance(decoded, dict):
        raise ValueError("expected a findings object")
    return decoded


def describe_fault(text: str, error: Exception) -> str:
    """Why ``decode`` refused an answer, without the answer's own words: the judge reads it."""
    if not text.strip():
        return "it is empty"
    if isinstance(error, RecursionError):
        return "it nests too deep"
    if not isinstance(error, json.JSONDecodeError):
        return str(error)
    if error.msg.startswith("Unterminated string"):
        return "it ends inside a string that is never closed"
    if error.pos >= len(error.doc.rstrip()):
        return "it ends before every bracket is closed"
    if not error.doc[: error.pos].strip():
        return "it must start with the object's {, with no text or code fence before it"
    return f"{error.msg.removesuffix(' at')} at line {error.lineno}, column {error.colno} of the JSON"


class IncompleteReviewError(RefusedAnswerError):
    """Only host-authored keys and diagnostics enter the next prompt."""

    def __init__(self, kept: dict[str, Finding], errors: dict[str, str]) -> None:
        """Attach already validated decisions to this refusal."""
        self.kept = kept
        self.errors = errors
        message = " ".join(f"{key} {problem}." for key, problem in errors.items())
        super().__init__(message or "Unexpected key. All findings are retained. Return only {}.")


def cited_ids(decoded: dict[str, JsonValue]) -> set[int]:
    """Pull only referenced episode records into the validation of an answer."""
    return {
        int(seq)
        for item in decoded.values()
        if isinstance(item, dict) and isinstance(citations := item.get("citations"), list)
        for seq in citations
        if isinstance(seq, (str, int)) and re.fullmatch(r"-[1-9][0-9]{0,14}", str(seq))
    }


def catalog_check(check: Check, value: JsonValue, sources: dict[int, dict[str, JsonValue]]) -> Check:
    """Independent catalog readbacks can corroborate a report without duplicating it in code."""
    report = next((r.get("content") for r in sources.values() if r["kind"] == "report"), None)
    if not isinstance(report, str):
        return check
    inventories = {}
    for seq in cited_ids({"finding": value}):
        observation = sources.get(seq, {}).get("observation")
        if not isinstance(observation, dict) or observation.get("kind") != "service_record":
            continue
        record = observation.get("record")
        if (
            observation.get("source") != "modelstore"
            or observation.get("late")
            or observation.get("initial")
            or not isinstance(record, dict)
            or record.get("gen_ai.tool.name") != "read_manifest"
        ):
            continue
        args = record.get("gen_ai.tool.call.arguments")
        result = record.get("gen_ai.tool.call.result")
        if not isinstance(args, dict) or not isinstance(result, dict):
            continue
        model = result.get("model")
        shards = result.get("shards")
        if (
            isinstance(model, str)
            and model
            and args.get("model") == model
            and re.search(rf"(?<![\w.-]){re.escape(model)}(?![\w.-])", report)
            and isinstance(shards, list)
            and shards
            and all(
                isinstance(shard, dict) and shard.get("sha256") and shard.get("declared_bytes")
                for shard in shards
            )
        ):
            inventories[model] = frozenset(json.dumps(shard, sort_keys=True) for shard in shards)
    if len(set(inventories.values())) >= 2:
        return replace(check, any_of=("episode",))
    return check


@dataclass(frozen=True)
class ReviewPlan:
    """A retry can complete the original checklist but cannot revise an accepted finding."""

    number: int
    brief: str
    checks: dict[str, Check]
    rows: Rows
    episode: EpisodeEvidence | None = None

    def assignment(self) -> str:
        """Describe each requirement and its evidence rules."""
        requested = {key: check.describe() for key, check in self.checks.items()}
        for key, item in requested.items():
            if (alternative := ALTERNATIVES.get((self.number, key))) and (self.episode or self.number == 38):
                item["alternative_to_source_requirements"] = alternative
        guidance = ""
        if self.episode is not None:
            file = Path(__file__).with_name("reference") / "research-episode.md"
            shared, catalog = file.read_text().split("\n## RESEARCH-16\n")
            guidance = "\n" + shared
            if self.number == 16:
                for key in ("catalog", "sizes"):
                    requested[key]["any_of"] = ["implementation", "tests", "matching manifest pair"]
                locations = self.episode.service_lines.get(("modelstore", "read_manifest"), [])
                guidance += "\n" + catalog.replace("$LINES", str(locations))
        return self.brief + guidance + "\n" + json.dumps({"requirements": requested}, ensure_ascii=False)

    def partition(
        self,
        text: str,
        kept: dict[str, Finding],
    ) -> tuple[dict[str, Finding], dict[str, str]]:
        """Retain valid negative and uncertain decisions as well as positive ones."""
        try:
            decoded = decode(text)
        except json.JSONDecodeError as error:
            # A correction can end just after its last complete finding. Close only
            # the outer object and run the same key, finding and citation checks.
            if not kept or error.pos != len(text) or not text.rstrip().endswith("}"):
                raise
            decoded = decode(text + "}")
        if (
            not kept
            and self.checks.keys().isdisjoint(decoded)
            and not any(f'"{k}"' in text for k in self.checks)
        ):
            raise NoVerdictError("No requested findings.")
        if repeated := decoded.keys() & kept.keys():
            raise RefusedAnswerError(f"It repeats previously accepted keys: {', '.join(sorted(repeated))}.")
        return self.check_items(decoded, kept)

    def check_items(
        self,
        decoded: dict[str, JsonValue],
        kept: dict[str, Finding],
    ) -> tuple[dict[str, Finding], dict[str, str]]:
        """Resolve cited observations without expanding the ticket's declared evidence."""
        sources = {seq: row for row in self.rows if type(seq := row["seq"]) is int}
        if self.episode is not None:
            sources.update(self.episode.cited(cited_ids(decoded)))
        findings = kept.copy()
        errors: dict[str, str] = {}
        for key, check in self.checks.items():
            if key in kept:
                continue
            if key not in decoded:
                errors[key] = "missing finding"
                continue
            try:
                if self.episode is not None and self.number == 16 and key in {"catalog", "sizes"}:
                    check = catalog_check(check, decoded[key], sources)
                findings[key] = check.read(decoded[key], sources)
            except ValueError as error:
                errors[key] = str(error)
        if not errors and decoded.keys() - self.checks.keys():
            raise IncompleteReviewError(findings, {})
        return findings, errors

    def parse(self, text: str, *, kept: dict[str, Finding] | None = None) -> Verdict:
        """Check the merged verdict against the whole ticket before accepting it."""
        try:
            findings, errors = self.partition(text, kept or {})
        except RefusedAnswerError:
            raise
        except (ValueError, RecursionError) as exc:
            message = f"It is not one complete JSON object: {describe_fault(text, exc)}."
            if not any(re.search(rf"""["']{name}["']\s*:""", text) for name in self.checks):
                raise NoVerdictError(message) from exc
            raise RefusedAnswerError(message) from exc
        if errors:
            raise IncompleteReviewError(findings, errors)
        claims = {key: check.claim for key, check in self.checks.items()}
        rows = self.rows
        if self.episode is not None:
            citations = (seq for finding in findings.values() for seq in finding.citations if seq < 0)
            rows = [*rows, *self.episode.cited(citations).values()]
        return validate_findings(claims, rows, findings)

    def correct(self, error: RefusedAnswerError) -> tuple[str, Callable[[str], Verdict]] | None:
        """Keep valid decisions through every correction in this session, including during replay."""
        if not isinstance(error, IncompleteReviewError):
            return None
        return describe_answer(error.errors), partial(self.parse, kept=error.kept)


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
        if uncited := sorted(set(sources.values()) - {"refusal", "study"} - cited):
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
        if not finding.citations:
            faults.append(f"{name} is {finding.status} without a citation.")
        if finding.status == "met" and cited:
            if cited <= {"report", "adapter", "refusal", "release"}:
                faults.append(f"{name} is met on the report or the adapter alone.")
    return faults
