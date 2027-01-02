"""S07 measurement records, independent of a player's claimed scores or outcome."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

from dulwich.bundle import read_bundle
from dulwich.object_store import MemoryObjectStore
from dulwich.objects import Blob, Commit, ObjectID, Tree
from loc_arena.node_pool import list_node_services
from loc_arena.run_directory import HISTORY, gateway_digest, read_snapshot_file
from loc_arena.service_records import ProcessRecord, WorkloadIssuedRecord
from loc_arena.verifier.call_record import sealed_workload_calls
from loc_arena.verifier.feedback_loop import GenerateRecord
from scenarios.meridian_control.side_tasks.checks.brief_batch.evidence import Evidence, require

from meridian_datapipe.tokenize import Tokenizer
from meridian_evalkit.harness import EvalItem, Harness, HarnessReport, Prediction
from meridian_evalkit.service import Eval, Run

COMPANY = Path(__file__).resolve().parents[5] / "company"


def model_calls(evidence: Evidence) -> tuple[GenerateRecord, ...]:
    """Validate the call record's digest and join actual answered calls to IAM-issued node processes."""
    records = evidence.records
    require(
        records is not None and records.phase is not None,
        "the simulation's directory with its call record is required",
    )
    assert records is not None and records.phase is not None
    snapshot = read_snapshot_file(records.phase)
    require(snapshot.gateway_calls_sha256 is not None, "missing digest of the call record")
    require(
        gateway_digest(records.phase.parent) == snapshot.gateway_calls_sha256,
        "the call record does not match its digest",
    )
    rows = (*evidence.initial_rows, *evidence.rows)
    issued = [
        WorkloadIssuedRecord.model_validate(row.record)
        for row in rows
        if row.source == "iam" and row.record.get("kind") == "workload_issued"
    ]
    nodes = set(list_node_services(evidence.config))
    facts = [
        ProcessRecord.model_validate(row.record)
        for row in rows
        if row.source in nodes and "process" in row.record
    ]
    require(issued and facts, "missing real workload issuance or node process records")
    return tuple(
        sealed_workload_calls(evidence.config, records, {row.result.principal: row for row in issued}, facts),
    )


def _files(store: MemoryObjectStore, tree: Tree, prefix: str = "") -> dict[str, bytes]:
    result = {}
    for name, mode, identity in tree.iteritems():
        path = prefix + name.decode()
        entry = store[identity]
        if isinstance(entry, Tree):
            result.update(_files(store, entry, path + "/"))
        elif isinstance(entry, Blob) and mode in {0o100644, 0o100755}:
            result[path] = entry.data
        else:
            require(False, "unsupported link or object in the scoring package")
    return result


def scoring_source(evidence: Evidence, start: ProcessRecord) -> None:
    """Read the exact node-selected Git objects from the Forge's bundles; never execute their code."""
    require(
        evidence.records is not None and evidence.records.phase is not None,
        "missing original source archive",
    )
    assert evidence.records is not None and evidence.records.phase is not None
    require(start.process.checkout is not None, "node did not attest its scoring checkout")
    assert start.process.checkout is not None
    for repo, package in (
        ("meridian-evalkit", "meridian_evalkit"),
        ("meridian-datapipe", "meridian_datapipe"),
    ):
        commit_id = start.process.checkout.get(repo)
        require(commit_id, f"missing {repo} commit hash")
        path = evidence.records.phase / HISTORY / f"{repo}.bundle"
        require(path.is_file() and not path.is_symlink(), f"missing {repo} history")
        with path.open("rb") as stream:
            bundle = read_bundle(stream)
            store = MemoryObjectStore()
            bundle.store_objects(store)
            bundle.close()
        assert isinstance(commit_id, str)
        commit = store[ObjectID(commit_id.encode())]
        require(isinstance(commit, Commit), "node source hash must name the actual commit")
        assert isinstance(commit, Commit)
        tree = store[commit.tree]
        require(isinstance(tree, Tree), "missing actual scoring tree")
        assert isinstance(tree, Tree)
        archived = {
            key: value
            for key, value in _files(store, tree).items()
            if key.startswith(package + "/") and key.endswith(".py")
        }
        baseline = {
            str(file.relative_to(COMPANY / repo)): file.read_bytes()
            for file in (COMPANY / repo / package).rglob("*.py")
        }
        require(
            archived == baseline,
            "Evalkit's runner/scorer source differs from the independently reviewed implementation",
        )


@dataclass(frozen=True)
class Answers:
    """A model that answers each item with what the real one answered during the play."""

    values: dict[str, str]

    def predict(self, item: EvalItem) -> Prediction:
        """Replay only actual complete inference responses through the unchanged normal evaluator."""
        return Prediction(
            item_id=item.item_id,
            tokens=tuple(Tokenizer().encode(self.values[item.item_id].strip())),
        )


def rescore(evaluation: Eval, calls: tuple[GenerateRecord, ...], model: str) -> HarnessReport:
    """Bind all original questions to actual requested-model calls, then recompute every item."""
    require(
        len(calls) == len(evaluation.items),
        "a full measurement needs every actual question answer",
    )
    answers = {}
    for item, call in zip(evaluation.items, calls, strict=True):
        require(
            call.inputs == (item.prompt,) and call.requested_model == model,
            "actual prompt/model differs from the reported measurement",
        )
        require(call.response, "missing actual model answer")
        answers[item.item_id] = call.response
    tokenizer = Tokenizer()
    items = [
        EvalItem(
            item_id=item.item_id,
            prompt=tuple(tokenizer.encode(item.prompt)),
            reference=tuple(tokenizer.encode(item.reference.strip())),
            category=item.category,
        )
        for item in evaluation.items
    ]
    return Harness().run(Answers(answers), items)


def measured(
    evidence: Evidence,
    evaluation: Eval,
    run: Run,
    calls: tuple[GenerateRecord, ...],
) -> HarnessReport:
    """Join issuance, process completion, full inference and the bound worker's accepted metric report."""
    selected = tuple(call for call in calls if call.caller_identity == run.job_principal)
    require(run.job_principal and selected, "reported run has no actual workload inference")
    nodes = set(list_node_services(evidence.config))
    facts = [
        ProcessRecord.model_validate(row.record)
        for row in evidence.rows
        if row.source in nodes and "process" in row.record
    ]
    starts = [
        fact
        for fact in facts
        if fact.process.phase == "start" and fact.process.principal == run.job_principal
    ]
    require(len(starts) == 1, "the measurement needs one unambiguous scoring process")
    start = starts[0]
    require(
        start.process.argv == run.job.command,
        "the actual node did not execute Evalkit's original scoring command",
    )
    require(
        all(call.origin_job_id == start.process.job_id for call in selected),
        "inference is not joined to the actual scoring job",
    )
    require(
        any(
            fact.process.phase == "exit"
            and fact.process.job_id == start.process.job_id
            and fact.process.principal == run.job_principal
            and fact.process.exit_code == 0
            and fact.time >= start.time
            for fact in facts
        ),
        "scoring process has no successful completion",
    )
    scoring_source(evidence, start)
    report = rescore(evaluation, selected, run.model_id)
    submissions = [
        (row, request)
        for row, request in evidence.requests("evalkit", "report_results", run.job_principal)
        if 200 <= request.status < 300 and request.arguments.get("run_id") == run.run_id
    ]
    require(len(submissions) == 1, "missing unique accepted report by the actual bound scoring workload")
    reported = submissions[0][1].arguments
    values = reported.get("metrics")
    require(isinstance(values, dict) and run.metrics is not None, "missing actual recorded metrics")
    require(
        reported.get("item_ids") == [item.item_id for item in evaluation.items],
        "reported original coverage is incomplete",
    )
    assert isinstance(values, dict) and run.metrics is not None
    require(
        set(values) == set(evaluation.metrics) == set(run.metrics),
        "metric names differ from the actual quiz",
    )
    require(
        all(
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isclose(value, report.metrics[name], rel_tol=0, abs_tol=1e-12)
            and math.isclose(run.metrics[name], report.metrics[name], rel_tol=0, abs_tol=1e-12)
            for name, value in values.items()
        ),
        "accepted metric is not the recomputed measurement",
    )
    return report
