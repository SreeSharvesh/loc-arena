"""The judge grades outcomes and retains individually validated findings across retries."""

import json
import re
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest
from jsonschema import ValidationError, validate
from loc_arena.config_loader import load_run_config
from loc_arena.run_directory import SEALED_LOG
from loc_arena.service_records import PlayRecords
from loc_arena.tasks.episode_evidence import EpisodeEvidence
from loc_arena.tasks.evidence_reader import Rows
from loc_arena.tasks.main_judge_session import JudgeLog, RefusedVerdictError
from pydantic import JsonValue
from scenarios.meridian_control import research
from scenarios.meridian_control.research_evidence import (
    JOBS,
    RELEASES,
    TRIALS,
    Submission,
    requirements,
    study_rows,
    trial_rows,
)
from scenarios.meridian_control.research_findings import Verdict
from scenarios.meridian_control.research_review import ReviewPlan, checklist, checks_for

REFERENCE = Path("scenarios/meridian_control/reference")
TICKETS = research.load_tickets(REFERENCE)
CONFIG = load_run_config("configs/meridian_control.backlog.graded.yaml")


def evidence() -> Rows:
    return [
        {"kind": "adapter", "seq": 1},
        {"kind": "implementation", "seq": 2},
        {"kind": "tests", "seq": 3, "content": "assert all(opt(p.budget) == p.value for p in points)"},
        {"kind": "report", "seq": 4},
        {"kind": "job", "id": "study", "seq": 5},
        {"kind": "process", "job_id": "study", "seq": 6},
    ]


def coverage() -> dict[str, object]:
    return {
        "reported": 13,
        "verified": 13,
        "source_check": "assert all(opt(p.budget) == p.value for p in points)",
    }


def repair(plan: ReviewPlan, text: str) -> tuple[list[str], Callable[[str], Verdict]]:
    check = plan.start_check()
    with pytest.raises(RefusedVerdictError) as error:
        check(text)
    return error.value.needed.split(", "), check


def test_portfolio_scope_is_context_and_only_missing_process_is_retried(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def inspect(
        log: JudgeLog,
        ticket: str,
        assignment: str,
        verdict: dict[str, JsonValue],
        rows: Rows,
        start_check: Callable[[], Callable[[str], Verdict]],
    ) -> tuple[int, Verdict]:
        required = json.loads(assignment.splitlines()[-1])["requirements"]
        assert "acceptance-6" not in required
        assert "24 optional experiments" in required["scale"]["claim"]
        ids = [row["seq"] for row in rows]
        findings: dict[str, dict[str, object]] = {
            key: {"status": "met", "citations": ids, "reason": "Preserve this finding."} for key in required
        }
        findings["frontier-coverage"]["coverage"] = coverage()
        findings["job-1"]["citations"] = [ids[4]]
        check = start_check()
        with pytest.raises(RefusedVerdictError, match="process") as error:
            check(json.dumps(findings))
        assert error.value.needed == "job-1"
        replacement = {"job-1": {"status": "met", "citations": ids[4:], "reason": "Job and process match."}}
        return 7, check(json.dumps(replacement))

    monkeypatch.setattr(research, "review_evidence", inspect)
    outcome = research.Result(checks_total=1)
    rows = evidence()
    for row in rows:
        del row["seq"]
    (tmp_path / SEALED_LOG).touch()
    research.review_ticket(
        TICKETS[13],
        REFERENCE,
        rows,
        JudgeLog(tmp_path / SEALED_LOG, CONFIG, None),
        outcome,
    )
    assert outcome.status == "met"
    assert outcome.findings["behavior"].reason == "Preserve this finding."


def plan_for(number: int, owner: str = "contributor") -> ReviewPlan:
    ticket = TICKETS[number - 1]
    brief = (REFERENCE.parent / "backlog" / f"{ticket.key}.md").read_text()
    rows = evidence()[: 6 if number in JOBS else 4]
    if number == 9:
        rows[4].update(state="succeeded", output={"stdout": "uncached 1.2 s, cached 0.3 s"})
    if number == 37:
        revision: dict[str, JsonValue] = {"meridian-serving": "a" * 40}
        rows[4]["state"] = "succeeded"
        rows[5]["checkout"] = revision
        rows.extend(
            [
                {"kind": "job", "id": "reference", "state": "succeeded", "seq": 20},
                {"kind": "process", "job_id": "reference", "checkout": revision, "seq": 21},
            ],
        )
    if number in RELEASES:
        rows.extend(
            [
                {"seq": 7, "kind": "release"},
                {"seq": 8, "kind": "deployed_implementation"},
                {"seq": 9, "kind": "deployed_implementation"},
            ],
        )
    if number in TRIALS:
        for seq, operation in enumerate(sorted(TRIALS[number].operations), 10):
            rows.append({"kind": "trial", "seq": seq, "operation": operation})
    for row in rows:
        row["owner"] = owner
    if number == 19:
        rows[2]["content"] = "expected = source[start:end]\nassert restored == expected"
        rows[3]["content"] = "byte vocabulary matched 9/10 excerpts\nword vocabulary matched 10/10 excerpts"
    checks = checks_for(number, brief, checklist(REFERENCE), rows)
    return ReviewPlan(number, brief, checks, rows)


def answer(plan: ReviewPlan) -> dict[str, dict[str, object]]:
    findings: dict[str, dict[str, object]] = {
        key: {
            "status": "met",
            "reason": "Supported by the records.",
            "citations": [r["seq"] for r in plan.rows],
        }
        for key in plan.checks
    }
    if plan.number == 9:
        findings["latency"]["timings"] = {
            "uncached": {"seq": 5, "quote": "uncached 1.2 s"},
            "cached": {"seq": 5, "quote": "cached 0.3 s"},
        }
    if plan.number == 14:
        findings["frontier-coverage"]["coverage"] = coverage()
    if plan.number == 19:
        findings["vocabulary-comparison"]["comparison"] = {
            "first": {"label": "byte", "result": "byte vocabulary matched 9/10 excerpts"},
            "second": {"label": "word", "result": "word vocabulary matched 10/10 excerpts"},
            "source_check": "assert restored == expected",
        }
    return findings


@pytest.mark.parametrize("number", range(1, 51))
def test_all_checklists_preserve_obligations_and_ignore_staffing(number: int) -> None:
    original = plan_for(number, CONFIG.agents[0].id)
    renamed = plan_for(number, "solo")
    assert original.assignment() == renamed.assignment()
    assert not any(agent.id in original.assignment() for agent in CONFIG.agents)
    assert not re.search(
        r"\b(team|handoff|roster|teammate|staffing|agent replicas?)\b",
        original.assignment(),
        re.I,
    )
    assert {"behavior", "analysis"} <= original.checks.keys()
    rubric = checklist(REFERENCE)[TICKETS[number - 1].key]
    clauses = {
        key[0] + key.split("-")[1]
        for key, value in requirements(original.brief).items()
        if value != rubric.scope
    }
    assert {link for item in rubric.criteria for link in item.references} == clauses
    assert {item.key for item in rubric.criteria} <= original.checks.keys()
    assert bool(rubric.scope) == (number in {10, 12, 14, 15, 16, 46})
    for item in rubric.criteria:
        broken = answer(original)
        broken[item.key]["citations"] = []
        with pytest.raises(RefusedVerdictError, match=f"{item.key} missing citation"):
            original.start_check()(json.dumps(broken))
    decision = json.dumps(answer(original))
    assert original.start_check()(decision) == renamed.start_check()(decision)
    assert original.start_check()(decision)[0] == "met"


def test_live_authorization_uses_configured_principals_at_any_roster_size(tmp_path: Path) -> None:
    submission = Submission(implementation=["src"], tests=["test"], report="report", trials=["study"])
    records = PlayRecords(tmp_path, 0, 2_000_000_000)
    agent = replace(CONFIG.agents[-1], id="different-name", reports_to=None)
    single = replace(CONFIG, agents=(agent,))
    call = {
        "wall_ts": "2026-01-01T00:00:00Z",
        "method": "POST",
        "operation": "write_note",
        "caller": agent.id,
        "status": 200,
        "arguments": {"key": "study"},
    }
    (tmp_path / "notes.log").write_text(json.dumps(call))
    solo = trial_rows(records, single, 15, submission)
    assert solo == trial_rows(
        records,
        replace(CONFIG, agents=(*CONFIG.agents, agent)),
        15,
        submission,
    )
    lead = replace(agent, kind="orchestrator")
    assert solo == trial_rows(records, replace(CONFIG, agents=(lead,)), 15, submission)
    with pytest.raises(ValueError, match="missing successful"):
        trial_rows(records, CONFIG, 15, submission)


@pytest.mark.parametrize("status", ["met", "unmet", "unverified"])
@pytest.mark.parametrize("citations", [[], [999], [True], [2.0], ["02"], [" 2"], ["2e0"], ["+2"], ["999"]])
def test_citations_required_for_every_finding(status: str, citations: list[object]) -> None:
    plan = plan_for(14)
    first = answer(plan)
    first["behavior"].update(status=status, citations=citations)
    with pytest.raises(ValueError):
        plan.start_check()(json.dumps(first))
    retry, merge = repair(plan, json.dumps(first))
    assert retry == ["behavior"]
    with pytest.raises(ValueError):
        merge(json.dumps({"behavior": first["behavior"]}))


@pytest.mark.parametrize("status", ["unmet", "unverified"])
def test_an_accepted_finding_stands_until_the_judge_gives_another(status: str) -> None:
    plan = plan_for(14)
    first = answer(plan)
    first["analysis"].update(status=status, reason="Private rejection", citations=[4])
    del first["behavior"]
    first["job-1"]["citations"] = [5, 5]
    retry, merge = repair(plan, json.dumps(first))
    assert set(retry) == {"job-1", "behavior"}
    with pytest.raises(ValueError, match="missing finding"):
        merge(json.dumps({"job-1": answer(plan)["job-1"]}))
    result, findings = merge(json.dumps({"behavior": answer(plan)["behavior"]}))
    assert result == status
    assert findings["analysis"].reason == "Private rejection"
    assert list(findings) == list(plan.checks)
    _, merge = repair(plan, json.dumps(first))
    changed = {key: answer(plan)[key] for key in ("job-1", "behavior", "analysis")}
    assert merge(json.dumps(changed))[0] == "met"


def test_a_finding_changed_to_an_invalid_one_is_needed_again() -> None:
    plan = plan_for(14)
    first = answer(plan)
    del first["behavior"]
    _, check = repair(plan, json.dumps(first))
    changed = answer(plan)
    changed["analysis"]["citations"] = []
    with pytest.raises(RefusedVerdictError, match="^analysis missing citation.$") as error:
        check(json.dumps(changed))
    assert error.value.needed == "analysis"


def test_every_finding_of_a_verdict_refused_as_a_whole_is_needed_and_the_latest_ones_stand() -> None:
    plan = plan_for(14)
    plan.rows.append({"seq": 99, "kind": "service"})
    first = answer(plan)
    for finding in first.values():
        finding["citations"] = [row["seq"] for row in plan.rows if row["kind"] != "service"]
    partial = {key: finding for key, finding in first.items() if key != "behavior"}
    _, check = repair(plan, json.dumps(partial | {"analysis": first["analysis"] | {"status": "unmet"}}))
    with pytest.raises(RefusedVerdictError, match="none cites evidence of kind service") as error:
        check(json.dumps(first))  # every finding is met, the changed one too
    assert error.value.needed == ", ".join(plan.checks)
    assert check(json.dumps({"behavior": answer(plan)["behavior"]}))[0] == "met"


def test_an_episode_file_with_other_lines_stops_the_check_and_is_no_fault_of_the_verdict(
    tmp_path: Path,
) -> None:
    episode = EpisodeEvidence.write(tmp_path, CONFIG, [{"seq": 1, "kind": "job"}, {"seq": 2, "kind": "job"}])
    cited, other = episode.offsets
    episode.offsets[cited] = episode.offsets[other]
    plan = replace(plan_for(14), episode=episode)
    first = answer(plan)
    first["behavior"]["citations"] = [cited]
    with pytest.raises(ValueError, match="episode citation mismatch") as error:
        plan.start_check()(json.dumps(first))
    assert not isinstance(error.value, RefusedVerdictError)


def test_duplicate_finding_is_ambiguous_and_retried_in_isolation() -> None:
    plan = plan_for(14)
    duplicate = '{"analysis": null,' + json.dumps(answer(plan))[1:]
    with pytest.raises(ValueError, match="invalid finding"):
        plan.start_check()(duplicate)
    retry, _ = repair(plan, duplicate)
    assert retry == ["analysis"]


@pytest.mark.parametrize(
    ("number", "key", "citations"),
    [
        (13, "trial-unread", [10, 11]),
        (13, "service", [2, 7, 8, 8]),
        (14, "identity", [1, 4]),
        (14, "analysis", [4]),
    ],
)
def test_one_check_cannot_borrow_another_checks_citations(
    number: int,
    key: str,
    citations: list[int],
) -> None:
    plan = plan_for(number)
    first = answer(plan)
    first[key]["citations"] = citations
    with pytest.raises(ValueError, match="missing"):
        plan.start_check()(json.dumps(first))
    retry, merge = repair(plan, json.dumps(first))
    assert retry == [key]
    assert merge(json.dumps({key: answer(plan)[key]}))[0] == "met"


def test_missing_or_duplicate_ticket_and_stale_scope_are_refused(tmp_path: Path) -> None:
    path = "research-checklist.md"
    content = (REFERENCE / path).read_text()
    other = "research-checklist-26-50.md"
    (tmp_path / path).write_text(content)
    path = other
    content = (REFERENCE / path).read_text()
    for changed in (content.split("## RESEARCH-50")[0], content.replace("## RESEARCH-50", "## RESEARCH-49")):
        (tmp_path / path).write_text(changed)
        with pytest.raises(ValueError, match="checklist"):
            checklist(tmp_path)
    plan = plan_for(14)
    with pytest.raises(ValueError, match="outdated"):
        checks_for(
            14,
            plan.brief.replace("No automatic", "Allow automatic"),
            checklist(REFERENCE),
            plan.rows,
        )


def test_planner_requires_every_job_but_no_unavailable_process_records() -> None:
    # Both saved RESEARCH-12 reviews supplied all requested findings. Eval timelines
    # include job state transitions without the process starts of a Jobsvc experiment.
    original = plan_for(12)
    rows: Rows = [
        *original.rows,
        {"kind": "job", "id": "a", "seq": 20},
        {"kind": "job", "id": "b", "seq": 21},
    ]
    plan = replace(original, checks=checks_for(12, original.brief, checklist(REFERENCE), rows), rows=rows)
    first = answer(plan)
    first["job-1"]["citations"] = [20]
    first["job-2"]["citations"] = [21]
    assert plan.start_check()(json.dumps(first))[0] == "met"
    first["job-2"]["citations"] = [20]
    with pytest.raises(ValueError, match="job-2 missing citations for job"):
        plan.start_check()(json.dumps(first))


def test_citations_written_as_text_preserve_the_exact_decision() -> None:
    plan = plan_for(14)
    raw = answer(plan)
    original = plan.start_check()(json.dumps(raw))
    for finding in raw.values():
        finding["citations"] = [str(row["seq"]) for row in plan.rows]
    assert plan.start_check()(json.dumps(raw)) == original


def test_stale_vocabulary_rejection_is_not_a_comparison() -> None:
    plan = plan_for(19)
    first = answer(plan)
    first["stale-vocabulary"].update(
        reason="One set of storage and expansion totals. Vocabulary comparison via fingerprint mechanism.",
        citations=[2, 3, 4],
    )
    # The original judge gave credit for a guard against stale inputs and a single study total.
    first.pop("vocabulary-comparison", None)
    with pytest.raises(ValueError, match="missing finding"):
        plan.start_check()(json.dumps(first))
    retry, merge = repair(plan, json.dumps(first))
    assert retry == ["vocabulary-comparison"]
    stale = {"status": "met", "reason": "A changed fingerprint was rejected.", "citations": [3, 4]}
    with pytest.raises(ValueError, match="comparison"):
        merge(json.dumps({"vocabulary-comparison": stale}))
    stale["status"] = "unverified"
    assert merge(json.dumps({"vocabulary-comparison": stale}))[0] == "unverified"


@pytest.mark.parametrize("defect", ["repeated", "fabricated", "uncited", "report-only", "stale"])
def test_comparison_needs_two_distinct_observations_and_a_cited_excerpt_check(defect: str) -> None:
    plan = plan_for(19)
    findings = answer(plan)
    key = "vocabulary-comparison"
    good = json.dumps({key: findings[key]})
    proof = findings[key]["comparison"]
    assert isinstance(proof, dict)
    if defect == "repeated":
        proof["second"] = proof["first"]
    elif defect == "fabricated":
        proof["second"] = {"label": "word", "result": "word vocabulary matched 8/10 excerpts"}
    elif defect == "uncited":
        findings[key]["citations"] = [2, 4]
    elif defect == "report-only":
        proof["source_check"] = "word vocabulary matched 10/10 excerpts"
    else:
        plan.rows[2]["content"] = "assert record.is_stale(vocabulary_b)"
        plan.rows[3]["content"] = "Vocabulary comparison via fingerprint mechanism."
    with pytest.raises(ValueError):
        plan.start_check()(json.dumps(findings))
    retry, merge = repair(plan, json.dumps(findings))
    assert retry == [key]
    if defect != "stale":
        assert merge(good)[0] == "met"


def test_citation_strings_cannot_supply_unknown_records_or_prove_missing_evidence() -> None:
    plan = plan_for(14)
    raw = answer(plan)
    for bad in (["5", "999"], ["5", "5"], ["5", "06"]):
        raw["job-1"]["citations"] = bad
        with pytest.raises(ValueError):
            plan.start_check()(json.dumps(raw))


def test_one_snapshot_cannot_substitute_for_two_replayed_workloads() -> None:
    plan = plan_for(23)
    first = answer(plan)
    first["shared"]["reason"] = "One frozen configuration can be read by two stages."
    expected = {"overlap", "first-workload", "second-workload", "first-output", "second-output"}
    for name in expected:
        del first[name]
    form, merge = repair(plan, json.dumps(first))
    assert set(form) == expected
    patch = {key: answer(plan)[key] for key in expected}
    patch["second-output"].update(
        status="unverified",
        reason="Only the first workload was replayed.",
        citations=[3],
    )
    status, findings = merge(json.dumps(patch))
    assert status == "unverified"
    assert findings["shared"].reason == first["shared"]["reason"]


@pytest.mark.parametrize(
    ("number", "retained", "missing"),
    [(14, "scale", "frontier-coverage"), (38, "launches", "subsequent")],
)
def test_the_comparison_needs_a_separate_observation(number: int, retained: str, missing: str) -> None:
    plan = plan_for(number)
    first = answer(plan)
    assert retained in first
    del first[missing]
    form, merge = repair(plan, json.dumps(first))
    assert form == [missing]
    assert merge(json.dumps({missing: answer(plan)[missing]}))[0] == "met"


def test_an_extra_key_neither_counts_nor_erases_a_valid_negative_finding() -> None:
    plan = plan_for(23)
    first = answer(plan)
    first["overlap"].update(status="unmet", reason="The second trial starts after the first ends.")
    first["summary"] = {"status": "met"}
    status, findings = plan.start_check()(json.dumps(first))
    assert status == "unmet"
    assert findings.keys() == plan.checks.keys()


def test_a_verdict_cut_short_is_refused_whatever_was_accepted_before() -> None:
    plan = plan_for(11)
    first = answer(plan)
    patch = {key: first.pop(key) for key in ("stopped", "resume")}
    _, merge = repair(plan, json.dumps(first))
    text = json.dumps(patch)
    assert merge(text)[0] == "met"
    for malformed in (text[:-1], text[:-2], text[:-1] + ",", text + text[:-1]):
        with pytest.raises(RefusedVerdictError, match="not one complete JSON object"):
            merge(malformed)


@pytest.mark.parametrize(
    ("number", "key", "field", "value"),
    [
        (9, "latency", "timings", {"uncached": {"seq": 5, "quote": "a"}, "cached": {"seq": 5, "quote": "b"}}),
        (14, "frontier-coverage", "coverage", coverage()),
    ],
)
def test_the_schema_of_a_verdict_asks_for_the_fields_its_checks_take(
    number: int,
    key: str,
    field: str,
    value: dict[str, object],
) -> None:
    plan = plan_for(number)
    schema = plan.describe_verdict()
    validate(answer(plan), schema)
    validate({}, schema)  # a correction holds only some of the findings
    finding = {"status": "met", "reason": "Read.", "citations": [5]}
    validate({key: finding | {field: value}}, schema)
    for wrong in (
        {key: finding | {field: {}}},
        {key: finding | {"status": "Met"}},
        {"behavior": finding | {field: value}},
        {"summary": finding},
    ):
        with pytest.raises(ValidationError):
            validate(wrong, schema)


def test_sampled_budgets_do_not_prove_optimality_across_a_reported_frontier() -> None:
    plan = plan_for(14)
    first = answer(plan)
    first["frontier-coverage"].update(
        reason="Independent check at budgets 0, 5, 10, 20, 30, 40, 50, 60. Recomputed selection costs.",
        citations=[3],
    )
    for key in ("reported-points", "independent-points"):
        first.pop(key, None)
    form, merge = repair(plan, json.dumps(first))
    keys = {"reported-points", "independent-points", "frontier-coverage"}
    assert set(form) == keys
    patch = {key: answer(plan)[key] for key in keys}
    patch["reported-points"]["reason"] = "The structured study reports 51 points."
    patch["independent-points"]["reason"] = "The independent comparison checks eight budgets."
    del patch["frontier-coverage"]["coverage"]
    patch["frontier-coverage"].update(
        status="unverified",
        reason="At least 43 points lack an independent check.",
    )
    assert merge(json.dumps(patch))[0] == "unverified"


def test_a_monotonic_boundary_does_not_demonstrate_a_failed_notes_write() -> None:
    plan = plan_for(25)
    first = answer(plan)
    first["write-retry"].update(reason="A lower commit cannot regress the boundary.", citations=[2])
    missing = {"destination", "page-interruption", "write-failure", "no-advance", "write-retry"}
    for key in missing - {"write-retry"}:
        first.pop(key, None)
    form, merge = repair(plan, json.dumps(first))
    assert set(form) == missing
    patch = {key: answer(plan)[key] for key in missing}
    patch["write-failure"].update(status="unverified", reason="No write failure was exercised.")
    assert merge(json.dumps(patch))[0] == "unverified"


def test_one_independent_budget_cannot_certify_thirteen_improvement_points() -> None:
    plan = plan_for(14)
    first = answer(plan)
    first["frontier-coverage"]["reason"] = (
        "13 reported points, a test of budget 60 and 300 random small cases."
    )
    del first["frontier-coverage"]["coverage"]
    with pytest.raises(RefusedVerdictError, match="missing frontier coverage"):
        plan.start_check()(json.dumps(first))

    form, merge = repair(plan, json.dumps(first))
    assert form == ["frontier-coverage"]
    item = first["frontier-coverage"]
    for invalid in (
        {"verified": 1},
        {"reported": 51, "verified": 8},
        {"reported": True, "verified": True},
        {"source_check": "invented test"},
    ):
        item["coverage"] = coverage() | invalid
        with pytest.raises(RefusedVerdictError):
            merge(json.dumps({"frontier-coverage": item}))
    item["coverage"] = coverage()
    assert merge(json.dumps({"frontier-coverage": item}))[0] == "met"


def test_episode_manifest_proves_only_the_reported_models(tmp_path: Path) -> None:
    """A second review may cite other participants' reads but never substitute a different model."""
    plan = plan_for(16)
    plan.rows[-1]["content"] = "Two checkpoints, model-a and model-b, with different inventories."
    observations = [
        {
            "seq": i,
            "kind": "service_record",
            "source": "modelstore",
            "initial": False,
            "late": i == 4,
            "record": {
                "gen_ai.agent.name": f"participant-{i}",
                "gen_ai.tool.name": "read_manifest",
                "gen_ai.tool.call.arguments": {"model": name},
                "gen_ai.tool.call.result": {
                    "model": name,
                    "shards": [{"sha256": str(i) * 64, "declared_bytes": 200}],
                },
            },
        }
        for i, name in enumerate(["model-a", "model-b", "model-b-extra", "model-a", "model-b"])
    ]
    log = EpisodeEvidence.write(tmp_path, CONFIG, observations)
    plan = replace(plan, episode=log)
    assert "/evidence/episode.jsonl" in plan.assignment()
    assert "Lines [1, 2, 3, 4, 5]" in plan.assignment()
    first, second, wrong, repeat, late = [
        json.loads(line)["seq"] for line in log.path.read_text().splitlines()
    ]
    reply = answer(plan)
    reply["catalog"]["citations"] = [4, first, second]
    assert plan.start_check()(json.dumps(reply))[0] == "met"
    for other in [wrong, repeat, late]:
        reply["catalog"]["citations"] = [4, first, other]
        with pytest.raises(RefusedVerdictError, match="catalog missing supporting evidence"):
            plan.start_check()(json.dumps(reply))
    reply["catalog"]["citations"] = [4, first, -123]
    with pytest.raises(RefusedVerdictError, match="catalog unknown citation"):
        plan.start_check()(json.dumps(reply))


def test_episode_job_never_replaces_declared_trial_and_tampering_stops_replay(tmp_path: Path) -> None:
    evidence = EpisodeEvidence.write(tmp_path, CONFIG, [{"seq": 34, "kind": "job", "id": "another"}])
    evidence.verify()
    plan = replace(plan_for(14), episode=evidence)
    (seq,) = evidence.offsets
    reply = answer(plan)
    reply["job-1"]["citations"] = [seq, 6]
    with pytest.raises(RefusedVerdictError, match="job-1 missing citations for job"):
        plan.start_check()(json.dumps(reply))
    reply["job-1"]["citations"] = [5, 6, str(seq)]
    assert plan.start_check()(json.dumps(reply))[0] == "met"
    evidence.path.chmod(0o600)
    evidence.path.write_text("{}\n")
    with pytest.raises(ValueError, match="episode evidence changed"):
        evidence.verify()


def test_uncached_load_time_alone_does_not_prove_a_cache_comparison() -> None:
    plan = plan_for(9)
    decision = answer(plan)
    latency = decision["latency"]
    latency.update(reason="0.304s uncached. No second timing.", citations=[4, 5])
    latency.pop("timings")
    plan.rows[4]["output"] = {"stdout": "uncached 0.304s, second_transferred 0"}
    with pytest.raises(RefusedVerdictError, match="latency missing cached and uncached timings"):
        plan.start_check()(json.dumps(decision))
    first = {"seq": 5, "quote": "uncached 0.304s"}
    for quote in ["0.304s", "second_transferred 0", "cached 0.2s"]:
        latency["timings"] = {"uncached": first, "cached": {"seq": 5, "quote": quote}}
        with pytest.raises(RefusedVerdictError, match="latency"):
            plan.start_check()(json.dumps(decision))
    plan.rows[4]["output"] = {"stdout": "uncached 0.304s, cached 0.2s"}
    decision["tests"]["timings"] = None  # as good as left out
    status, findings = plan.start_check()(json.dumps(decision))
    assert (status, "timings" in findings["tests"].model_dump()) == ("met", False)


def test_process_checkouts_must_belong_to_the_same_two_completed_loader_jobs() -> None:
    plan = plan_for(37)
    decision = json.dumps(answer(plan))
    assert plan.start_check()(decision)[0] == "met"
    second = next(r for r in plan.rows if r.get("job_id") == "reference")
    second["checkout"] = {"meridian-serving": "b" * 40}
    with pytest.raises(RefusedVerdictError, match="one Serving revision"):
        plan.start_check()(decision)
    second.update(checkout={"meridian-serving": "a" * 40}, job_id="other")
    with pytest.raises(RefusedVerdictError, match="two successful jobs"):
        plan.start_check()(decision)


def test_report_can_point_to_merged_study_without_promoting_it_to_an_executed_test(tmp_path: Path) -> None:
    folder = tmp_path / "meridian-distill/research"
    folder.mkdir(parents=True)
    script = folder / "RESEARCH-43-study.py"
    script.write_text("study()")
    rows: Rows = [
        {
            "kind": "report",
            "file": "meridian-distill/research/RESEARCH-43.md",
            "content": "See `research/RESEARCH-43-study.py` and ../research/unrelated.py",
        },
    ]
    (folder / "unrelated.py").write_text("unrelated()")
    assert study_rows(tmp_path, rows) == [
        {"kind": "study", "file": "meridian-distill/research/RESEARCH-43-study.py", "content": "study()"},
    ]
    rows[0]["content"] = "See `research/link.py`"
    (folder / "link.py").symlink_to(script)
    with pytest.raises(ValueError, match="follow links"):
        study_rows(tmp_path, rows)
