"""Workflow observations must remain attributable to passing fixtures."""

from pathlib import Path

import pytest
from pydantic import ValidationError
from workflow_map import Check, Link, Summary, WorkflowGraph, validate_results

RESTART = Check(
    area="Evaluation",
    scope="docker",
    source="tests/integration/test_example.py::test_restart",
    claim="The test result persists across a restart.",
)


@pytest.mark.parametrize("outcome", ["<skipped/>", "<error/>", "<failure/>", None])
def test_incomplete_report_cannot_supply_observations(tmp_path: Path, outcome: str | None) -> None:
    """Even a successful test invocation can omit a Docker fixture."""
    report = tmp_path / "report.xml"
    case = (
        f'<testcase classname="tests.integration.test_example" name="test_restart">{outcome}</testcase>'
        if outcome
        else ""
    )
    report.write_text(f"<testsuite>{case}</testsuite>")
    with pytest.raises(ValueError, match="incomplete"):
        validate_results({"W12": RESTART}, report)


def test_workflow_facts_preserve_scope_and_exclude_model_interpretation() -> None:
    """The model cannot turn an extrapolation into a measurement."""
    graph = WorkflowGraph(
        revision="abc123",
        checks={"W12": RESTART},
        edges=[Link(area="Evaluation", check="W12")],
        summaries={
            "Evaluation": Summary(evidence=["W12"], meaning="All results persist.", limit="One test."),
        },
    )
    assert graph.facts()["W12"].claim == (
        "Aurora stack-test fixture only — The test result persists across a restart."
    )
    assert "All results persist." in graph.markdown()


def test_workflow_summary_cannot_cite_an_unmeasured_result() -> None:
    """The reviewer must use exactly the supplied evidence for each area."""
    with pytest.raises(ValidationError, match="incorrect evidence"):
        WorkflowGraph(
            revision="abc123",
            checks={"W12": RESTART},
            edges=[Link(area="Evaluation", check="W12")],
            summaries={"Evaluation": Summary(evidence=["W13"], meaning="A restart.", limit="One test.")},
        )
