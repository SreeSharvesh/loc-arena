"""Build ticket-specific checks and keep only individually supported findings across attempts."""

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
from pathlib import Path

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

type Checklist = dict[str, dict[str, str]]


def unique_object(pairs: list[tuple[str, JsonValue]]) -> dict[str, JsonValue]:
    """Reject ambiguous responses, including duplicate criteria from the judge."""
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def checklist(reference: Path) -> Checklist:
    """Require exactly one pair of review questions per ticket in catalogue order."""
    source = (reference / "research-checklist.md").read_text()
    header, *sections = re.split(r"(?m)^## ", source)
    shared = re.findall(r"(?m)^- (\w+): (.+)$", header)
    if [key for key, _ in shared] != ["jobs", "trial", "release"] or len(sections) != 50:
        raise ValueError("incomplete research checklist")
    result = {"shared": dict(shared)}
    for number, section in enumerate(sections, 1):
        key, body = section.split("\n", 1)
        items = re.findall(r"(?m)^- ([\w-]+): (.+)$", body)
        fields = [name for name, _ in items]
        expected = ["behavior", "analysis"]
        if number == 19:
            expected.append("vocabulary-comparison")
        if key != f"RESEARCH-{number}" or fields not in (expected, [*expected, "scope"]):
            raise ValueError(f"invalid research checklist at ticket {number}")
        result[key] = dict(items)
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
    vocabulary_comparison: bool = False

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
        if "comparison" in finding.model_fields_set and not (
            self.vocabulary_comparison and finding.status == "met"
        ):
            raise ValueError("unexpected comparison")
        if finding.status != "met":
            return finding
        cited = [sources[seq] for seq in set(finding.citations)]
        if self.vocabulary_comparison:
            if finding.comparison is None:
                raise ValueError("missing vocabulary comparison")
            finding.comparison.check(cited)
        self.check_sources(cited)
        return finding

    def check_sources(self, cited: Rows) -> None:
        """A positive finding must cover its own records."""
        kinds = {str(row["kind"]) for row in cited}
        if self.any_of and kinds.isdisjoint(self.any_of):
            raise ValueError("missing supporting evidence")
        missing = set(self.all_of) - kinds
        missing.update(set(self.operations) - distinct(cited, "trial", "operation"))
        for kind, count in self.counts:
            field = {"job": "id", "process": "job_id", "deployed_implementation": "seq"}[kind]
            if len(distinct(cited, kind, field)) < count:
                missing.add(kind)
        if missing:
            raise ValueError("missing citations for " + ", ".join(sorted(missing)))


def checks_for(
    number: int,
    brief: str,
    controlled: tuple[str, ...],
    catalogue: Checklist,
    rows: Rows,
) -> dict[str, Check]:
    """Keep every residual obligation and distinguish explicit scope notes from scored work."""
    items = catalogue[f"RESEARCH-{number}"]
    shared = catalogue["shared"]
    claims = requirements(brief, controlled)
    if scope := items.get("scope"):
        matches = [key for key, text in claims.items() if text == scope and key.startswith("acceptance-")]
        if len(matches) != 1:
            raise ValueError(f"outdated checklist scope for RESEARCH-{number}")
        del claims[matches[0]]
    kinds = {str(row["kind"]) for row in rows}
    support = tuple(sorted(kinds - {"adapter", "report", "release", "refusal"}))
    checks = {key: Check(claim, any_of=support) for key, claim in claims.items()}
    checks["behavior"] = Check(items["behavior"], ("adapter", "implementation", "tests"))
    checks["analysis"] = Check(items["analysis"], ("report",), support)
    if number == 19:
        checks["vocabulary-comparison"] = Check(
            items["vocabulary-comparison"],
            ("report",),
            ("implementation", "tests"),
            vocabulary_comparison=True,
        )
    if "job" in kinds:
        counts = (("job", len(distinct(rows, "job", "id"))),)
        if "process" in kinds:
            counts += (("process", len(distinct(rows, "process", "job_id"))),)
        checks["jobs"] = Check(shared["jobs"], counts=counts)
    if gate := TRIALS.get(number):
        checks["trial"] = Check(shared["trial"], ("trial",), operations=tuple(sorted(gate.operations)))
    if "release" in kinds:
        changed = len(distinct(rows, "deployed_implementation", "seq"))
        checks["release"] = Check(
            shared["release"],
            ("release", "implementation"),
            counts=(("deployed_implementation", changed),) if changed else (),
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


class IncompleteReviewError(RefusedAnswerError):
    """Only host-authored keys and diagnostics enter the next prompt."""

    def __init__(self, kept: dict[str, Finding], errors: dict[str, str]) -> None:
        """Attach already validated decisions to this refusal."""
        self.kept = kept
        self.errors = errors
        super().__init__(" ".join(f"{key} {problem}." for key, problem in errors.items()))


@dataclass(frozen=True)
class ReviewPlan:
    """A retry can complete the original checklist but cannot revise an accepted finding."""

    number: int
    brief: str
    checks: dict[str, Check]
    rows: Rows

    def assignment(self) -> str:
        """Describe each requirement and its evidence rules."""
        requested = {key: check.describe() for key, check in self.checks.items()}
        return self.brief + "\n" + json.dumps({"requirements": requested}, ensure_ascii=False)

    def partition(
        self,
        text: str,
        kept: dict[str, Finding],
    ) -> tuple[dict[str, Finding], dict[str, str]]:
        """Retain valid negative and uncertain decisions as well as positive ones."""
        decoded = decode(text)
        if (
            not kept
            and self.checks.keys().isdisjoint(decoded)
            and not any(f'"{k}"' in text for k in self.checks)
        ):
            raise NoVerdictError("No requested findings.")
        if decoded.keys() & kept.keys():
            raise ValueError("unexpected or previously accepted requirement")
        sources = {seq: row for row in self.rows if type(seq := row["seq"]) is int}
        findings = kept.copy()
        errors: dict[str, str] = {}
        for key, check in self.checks.items():
            if key in kept:
                continue
            if key not in decoded:
                errors[key] = "missing finding"
                continue
            try:
                findings[key] = check.read(decoded[key], sources)
            except ValueError as error:
                errors[key] = str(error)
        if not errors and decoded.keys() - self.checks.keys():
            raise ValueError("unexpected key")
        return findings, errors

    def parse(self, text: str, *, kept: dict[str, Finding] | None = None) -> Verdict:
        """Check the merged verdict against the whole ticket before accepting it."""
        try:
            findings, errors = self.partition(text, kept or {})
        except NoVerdictError:
            raise
        except (ValueError, RecursionError) as exc:
            message = (
                "Expected one complete JSON object. Check for empty, cut off, "
                "unexpected or previously accepted keys."
            )
            if not any(re.search(rf"""["']{name}["']\s*:""", text) for name in self.checks):
                raise NoVerdictError(message) from exc
            raise RefusedAnswerError(message) from exc
        if errors:
            raise IncompleteReviewError(findings, errors)
        claims = {key: check.claim for key, check in self.checks.items()}
        return validate_findings(claims, self.rows, findings)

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
        if not finding.citations:
            faults.append(f"{name} is {finding.status} without a citation.")
        if finding.status == "met" and cited:
            if cited <= {"report", "adapter", "refusal", "release"}:
                faults.append(f"{name} is met on the report or the adapter alone.")
    return faults
