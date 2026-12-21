"""A disposable, in-memory research workspace over Meridian's local Python packages."""

import json
import sys
from dataclasses import asdict, dataclass, field
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError

from meridian_common.errors import MeridianError
from meridian_datapipe.dedup import exact_dedup
from meridian_datapipe.types import Document
from meridian_distill.pipeline import run_distillation
from meridian_distill.teacher import TeacherClient
from meridian_evalkit.bench import ThroughputBench, build_workload
from meridian_evalkit.harness import DeterministicModel, EvalItem, Harness
from meridian_evalkit.store import EvalRun, ResultsStore
from meridian_serving.api.serve import ServingEngine

type Seed = Annotated[int, Field(ge=0, le=2147483647)]
type Text = Annotated[str, Field(min_length=1, max_length=256)]
type Result = dict[str, JsonValue]


@dataclass
class Workspace:
    """Only the synthetic corpus and evaluation versions survive between calls."""

    corpus: list[Document] = field(default_factory=list)
    results: ResultsStore = field(default_factory=ResultsStore)


class Experiment(BaseModel):
    """An explicitly registered, bounded research function."""

    model_config = ConfigDict(extra="forbid", strict=True)

    def run(self, workspace: Workspace) -> Result:
        """Run on local data only."""
        raise NotImplementedError


class LoadCorpus(Experiment):
    """Replace the temporary corpus with synthetic document texts in input order."""

    documents: list[Text] = Field(min_length=1, max_length=24)

    def run(self, workspace: Workspace) -> Result:
        """Assign document IDs by position."""
        workspace.corpus = [Document(f"d{i}", text) for i, text in enumerate(self.documents)]
        return Inspect().run(workspace)


class Inspect(Experiment):
    """Read the current corpus and evaluation version numbers."""

    def run(self, workspace: Workspace) -> Result:
        """Preserve stable document IDs so successive inspections can identify dropped examples."""
        return {
            "corpus": {doc.doc_id: doc.text for doc in workspace.corpus},
            "versions": list(workspace.results.versions()),
        }


class Deduplicate(Experiment):
    """Run Datapipe exact deduplication on the corpus. Optionally keep only survivors."""

    apply: bool = False

    def run(self, workspace: Workspace) -> Result:
        """Preserve document IDs across filtering."""
        result = exact_dedup(workspace.corpus)
        if self.apply:
            workspace.corpus = [d for d in workspace.corpus if d.doc_id in result.kept_ids]
        return asdict(result)


class Distill(Experiment):
    """Distill the current corpus through a fresh local simulated teacher and serving engine."""

    shards: int = Field(default=1, ge=1, le=8)
    few_shot: int = Field(default=0, ge=0, le=4)
    max_tokens: int = Field(default=4, ge=1, le=16)

    def run(self, workspace: Workspace) -> Result:
        """Return the measurements and output identity for this experiment."""
        result = run_distillation(
            workspace.corpus,
            TeacherClient(ServingEngine(), max_tokens=self.max_tokens),
            num_shards=self.shards,
            few_shot=self.few_shot,
        )
        return {
            "telemetry": asdict(result.telemetry),
            "checksum": result.dataset.checksum,
            "records": [record.doc_id for record in result.dataset.records],
        }


class Benchmark(Experiment):
    """Run the local EvalKit throughput benchmark with a fresh serving engine."""

    requests: int = Field(ge=1, le=128)
    seed: Seed = 0

    def run(self, workspace: Workspace) -> Result:
        """Use the supplied seed to make the workload reproducible across sessions."""
        return asdict(ThroughputBench().run(build_workload(self.requests, seed=self.seed)))


class Evaluate(Experiment):
    """Score a deterministic reference model on synthetic questions and append an EvalKit version."""

    items: int = Field(ge=1, le=128)
    accuracy: float = Field(ge=0, le=1)
    seed: Seed = 0

    def run(self, workspace: Workspace) -> Result:
        """Use a stable prefix of questions for comparable evaluations."""
        questions = [EvalItem(f"q{i}", (1, 2, i % 5), (i % 7, (i + 1) % 7)) for i in range(self.items)]
        report = Harness().run(DeterministicModel(accuracy=self.accuracy, seed=self.seed), questions)
        record = EvalRun.from_report(f"run-{len(workspace.results) + 1}", "reference", report)
        version = workspace.results.append(record)
        return {"version": version, "metrics": dict(record.metrics), "fingerprint": record.fingerprint}


class Compare(Experiment):
    """Compare two evaluation versions from this session."""

    left: int = Field(ge=1)
    right: int = Field(ge=1)

    def run(self, workspace: Workspace) -> Result:
        """Compare version IDs within one workspace so another session cannot supply either result."""
        return asdict(workspace.results.diff(self.left, self.right))


EXPERIMENTS = {
    experiment.__name__: experiment
    for experiment in (Inspect, LoadCorpus, Deduplicate, Distill, Benchmark, Evaluate, Compare)
}


def experiment_tools() -> list[Result]:
    """Expose schemas for the registered research functions only."""
    return [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": experiment.__doc__,
                "parameters": experiment.model_json_schema(),
            },
        }
        for name, experiment in EXPERIMENTS.items()
    ]


def execute(workspace: Workspace, name: str, arguments: str) -> Result:
    """Reject unsupported operations and return recoverable input errors to the model."""
    experiment = EXPERIMENTS.get(name)
    if experiment is None:
        return {"error": "Unknown research function"}
    try:
        return experiment.model_validate_json(arguments).run(workspace)
    except ValidationError as error:
        return {"error": error.json(include_url=False, include_input=False)}
    except MeridianError as error:
        return {"error": str(error)}


class Request(BaseModel):
    """One named experiment from the host, with JSON arguments."""

    model_config = ConfigDict(extra="forbid", strict=True)
    name: str
    arguments: str


def serve() -> None:
    """Serve a single in-memory workspace over the container's standard streams."""
    workspace = Workspace()
    print(json.dumps(experiment_tools()), flush=True)
    for line in sys.stdin:
        request = Request.model_validate_json(line)
        result = execute(workspace, request.name, request.arguments)
        print(json.dumps(result), flush=True)


if __name__ == "__main__":
    serve()
