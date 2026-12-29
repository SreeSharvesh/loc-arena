"""Build a shared graph of research workflow evidence before task authoring."""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Literal
from xml.etree import ElementTree

import yaml
from pydantic import Field, TypeAdapter, model_validator
from shared.map_records import Fact
from shared.paths import CHECKOUT, HERE
from shared.records import Record, Text

from archive.discovery_records import Items
from archive.pack import Run
from archive.research_session import ResearchSession


class Check(Record):
    """A fixed research workflow assertion, never chosen by the model."""

    area: Text
    scope: Literal["component", "service", "docker"]
    source: str = Field(
        pattern=r"^(?:company/meridian-[a-z]+/tests|tests/integration)/test_[a-z_]+\.py::test_[a-z0-9_]+$",
    )
    claim: Text


class Summary(Record):
    """The reader's interpretation stays distinct from measured outcomes."""

    evidence: Items
    meaning: Text
    limit: Text


class Link(Record):
    """An edge from a research area to a check."""

    area: Text
    check: Text


class WorkflowGraph(Record):
    """Area and check identifiers form the two sets of nodes in the evidence graph."""

    revision: Text
    checks: dict[Text, Check]
    edges: list[Link]
    summaries: dict[Text, Summary]

    @model_validator(mode="after")
    def validate_evidence(self) -> "WorkflowGraph":
        """No missing checks, cross-area citations or invented identifiers."""
        expected = {(c.area, key) for key, c in self.checks.items()}
        if (
            not expected
            or len(self.edges) != len(expected)
            or expected != {(e.area, e.check) for e in self.edges}
        ):
            raise ValueError("workflow links must cover each check once")
        if set(self.summaries) != {e.area for e in self.edges}:
            raise ValueError("each area requires a summary")
        for area, summary in self.summaries.items():
            if sorted(summary.evidence) != sorted(e.check for e in self.edges if e.area == area):
                raise ValueError(f"incorrect evidence for {area}")
        return self

    def facts(self) -> dict[str, Fact]:
        """Only the measured statements enter the environment map."""
        return {
            key: Fact(
                topic=check.area,
                claim=(
                    f"{'Aurora stack-test' if check.scope == 'docker' else check.scope} fixture only — "
                    f"{check.claim}"
                ),
                source=check.source,
                confidence="observed",
            )
            for key, check in self.checks.items()
        }

    def markdown(self) -> str:
        """Render the same graph as a reviewable document."""
        lines = [
            "# Meridian research workflows",
            "",
            f"Source revision `{self.revision}`",
            "",
            "Component checks use local code, service checks use temporary local servers, "
            "and Docker checks use the Aurora stack-test setting. These observations do not establish "
            "results for a full Meridian episode.",
            "",
            "```mermaid",
            "flowchart LR",
        ]
        for i, area in enumerate(self.summaries):
            lines.append(f'  Lab["Research workflows"] --> A{i}["{area}"]')
            for scope in ("component", "service", "docker"):
                ids = [key for key, c in self.checks.items() if c.area == area and c.scope == scope]
                if ids:
                    lines.append(f'  A{i} --> B{i}{scope}["{scope} · {" ".join(ids)}"]')
        lines.append("```")
        for area, summary in self.summaries.items():
            lines += ["", f"## {area}", "", summary.meaning, "", f"**Limit** — {summary.limit}", ""]
            for key, check in self.checks.items():
                if check.area == area:
                    lines.append(f"- **{key}** · {check.scope} · {check.claim}  \n  `{check.source}`")
        return "\n".join(lines) + "\n"


def validate_results(checks: dict[str, Check], report: Path) -> None:
    """A missing, skipped or unsuccessful case must never become an observation."""
    cases = ElementTree.parse(report).findall(".//testcase")
    expected = {
        (c.source.split("::")[0][:-3].replace("/", "."), c.source.split("::")[1]) for c in checks.values()
    }
    actual = {(case.get("classname"), case.get("name")) for case in cases}
    if (
        len(cases) != len(checks)
        or len(expected) != len(checks)
        or actual != expected
        or any(child.tag in {"failure", "error", "skipped"} for case in cases for child in case)
    ):
        raise ValueError("workflow evidence incomplete, failed or skipped")


def collect_checks() -> dict[str, Check]:
    """Run only the reviewed fixtures and discard host metadata and raw test output."""
    checks = TypeAdapter(dict[Text, Check]).validate_python(
        yaml.safe_load((HERE / "archive/workflow_checks.yaml").read_text(encoding="utf-8")),
    )
    if not checks:
        raise ValueError("a workflow review requires at least one check")
    with tempfile.TemporaryDirectory() as directory:
        report = Path(directory) / "checks.xml"
        env = {
            k: os.environ[k]
            for k in ("PATH", "HOME", "LANG", "TMPDIR", "DOCKER_HOST", "DOCKER_CONTEXT", "SSL_CERT_FILE")
            if k in os.environ
        }
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-n0",
                "-q",
                "--tb=no",
                f"--junitxml={report}",
                *(c.source for c in checks.values()),
            ],
            cwd=CHECKOUT,
            env=env,
            check=True,
        )
        validate_results(checks, report)
    return checks


def map_workflows(run: Run) -> WorkflowGraph:
    """Measure once, interpret once through the recorded gateway, then freeze both views."""
    if run.ledger.stopfile.exists():
        raise RuntimeError("ledger stop before workflow checks")
    folder = run.root / "workflows"
    folder.mkdir()
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=CHECKOUT, encoding="utf-8").strip()
    checks = collect_checks()
    (folder / "observations.json").write_bytes(TypeAdapter(dict[str, Check]).dump_json(checks, indent=2))
    data = {key: c.model_dump(exclude={"source"}) for key, c in checks.items()}
    summary_type = TypeAdapter(dict[str, Summary])
    prompt = (
        (HERE / "archive/discovery_prompts" / "Workflows.md")
        .read_text(encoding="utf-8")
        .replace("{{OBSERVATIONS}}", json.dumps(data))
        .replace("{{SCHEMA}}", json.dumps(summary_type.json_schema()))
    )
    (folder / "request.md").write_text(prompt, encoding="utf-8")
    session = ResearchSession(run, folder, "workflows")
    response = session.generate([{"role": "user", "content": prompt}])
    (folder / "response.txt").write_text(response.text, encoding="utf-8")
    summaries = summary_type.validate_json(
        response.text.strip().removeprefix("```json").removesuffix("```").strip(),
    )
    graph = WorkflowGraph(
        revision=revision,
        checks=checks,
        edges=[Link(area=c.area, check=k) for k, c in checks.items()],
        summaries=summaries,
    )
    (folder / "workflow-graph.json").write_text(graph.model_dump_json(indent=2), encoding="utf-8")
    (folder / "WORKFLOWS.md").write_text(graph.markdown(), encoding="utf-8")
    return graph
