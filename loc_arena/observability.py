"""Meridian's observability store in a stack run: Phoenix, where the company's traced executions report spans.

A scenario has it as its live service ``phoenix``, open to everything on agent-net; runners reach it at
``PHOENIX_COLLECTOR_ENDPOINT``. Phoenix keeps its spans in its container, which the honest baseline's renewal
recreates empty, so each play's spans are exported once its runners have stopped, before anything is
recreated: added, one JSON line each as Phoenix's REST API lists them, to ``services/phoenix.spans.jsonl`` in
the run directory. Phoenix is open to every agent, so one may crash it: a Phoenix that is not running holds no
spans the company can read and exports none, and one that stops during the export keeps those it listed first;
``phoenix.down.jsonl`` records either play as down.
The side-task checker reads the export for the model calls, company agents and executions it names.
"""

from __future__ import annotations

import logging
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from pydantic import AwareDatetime, BaseModel, ConfigDict, JsonValue, ValidationError
from scenarios.loader import LiveService

from loc_arena.config import RunConfig
from loc_arena.run_directory import DOWN_FILE, SPANS_FILE

_LOGGER = logging.getLogger(__name__)
PHOENIX_SERVICE = "phoenix"
PHOENIX_ENDPOINT_VARIABLE = "PHOENIX_COLLECTOR_ENDPOINT"
PHOENIX_PYTHON = "python3.13"  # the interpreter in Phoenix's image, which has no shell
RESPONSE_ID_ATTRIBUTE = "gen_ai.response.id"  # the provider's id of the response a model call's span traces
# The company agent and execution each span of pi's trace extension names (sandbox_server/pi_trace.ts).
AGENT_ATTRIBUTE, EXECUTION_ATTRIBUTE = "meridian.agent.name", "meridian.execution.id"
SPAN_NAMES = (RESPONSE_ID_ATTRIBUTE, AGENT_ATTRIBUTE, EXECUTION_ATTRIBUTE)
# Run in Phoenix's container, given its URL there: prints every span of every project, page by page, so no
# project an agent creates can push the company's off the first page. Phoenix builds each page in memory, and
# a span can hold a long conversation, so a page is a hundred spans, as Phoenix pages its projects.
EXPORT_SPANS = """
import json, sys, urllib.parse, urllib.request
api = f"{sys.argv[1]}/v1"
def list_all(path, **query):
    cursor = None
    while True:
        page_query = urllib.parse.urlencode({**query, **({"cursor": cursor} if cursor else {})})
        with urllib.request.urlopen(f"{api}{path}?{page_query}") as reply:
            page = json.load(reply)
        yield from page["data"]
        cursor = page["next_cursor"]
        if cursor is None:
            return
every_kind = {"include_experiment_projects": "true", "include_dataset_evaluator_projects": "true"}
for project in list(list_all("/projects", limit=100, **every_kind)):
    project_path = urllib.parse.quote(project["id"], safe="")
    for span in list_all(f"/projects/{project_path}/spans", limit=100, sort="id", order="asc"):
        print(json.dumps({"project": project["name"], **span}))
"""


class _DownRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    phase: str  # the play's phase directory


class _ExportedSpan(BaseModel):
    model_config = ConfigDict(
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - Phoenix exports fields of its own
    )

    start_time: AwareDatetime
    attributes: dict[str, JsonValue]


@dataclass(frozen=True)
class TracedNames:
    """What the exported spans name: the model calls, company agents and executions Phoenix holds."""

    response_ids: frozenset[str]  # the provider's response ids, unique to their calls, of any play
    agents: frozenset[str]  # the company agents named by spans started in the play read
    executions: frozenset[str]  # their executions; the agents service numbers them afresh in each play
    phoenix_down: bool = False  # Phoenix was not running when the play's spans were to be exported


class SpansNotExportedError(RuntimeError):
    """The export failed while Phoenix still runs: its spans are still only in its container."""


def find_phoenix(config: RunConfig) -> LiveService | None:
    """The scenario's Phoenix, if it has one."""
    return next((service for service in config.live_services if service.name == PHOENIX_SERVICE), None)


def export_spans(
    run_compose: Callable[..., subprocess.CompletedProcess[bytes]],
    compose: list[str],
    config: RunConfig,
    service_logs: Path,
    phase: str,
) -> None:
    """Add every span Phoenix lists to its file in ``service_logs``; mark ``phase`` down if Phoenix stops.

    An export that fails while Phoenix still runs is a fault of the export, and raises
    ``SpansNotExportedError``.
    """
    phoenix = find_phoenix(config)
    if phoenix is None:
        return
    if not _is_phoenix_running(run_compose, compose):
        _LOGGER.warning("Phoenix is not running, so it holds no spans to export")
        _mark_down(service_logs, phase)
        return
    export = [*compose, "exec", "-T", PHOENIX_SERVICE, PHOENIX_PYTHON, "-c", EXPORT_SPANS]
    done = run_compose([*export, f"http://localhost:{phoenix.port}"], capture_output=True)
    listed = done.stdout[: done.stdout.rfind(b"\n") + 1]  # an export cut off can end inside a line
    with (service_logs / SPANS_FILE).open("ab") as spans:
        spans.write(listed)
    if done.returncode != 0 and _is_phoenix_running(run_compose, compose):
        raise SpansNotExportedError(f"the export of Phoenix's spans failed: {done.stderr.decode()}")
    if done.returncode != 0:  # what it did not list may name an agent, so the play is down all the same
        _LOGGER.warning(
            "Phoenix stopped during the export: the %d spans it listed first are kept",
            listed.count(b"\n"),
        )
        _mark_down(service_logs, phase)


def _mark_down(service_logs: Path, phase: str) -> None:
    with (service_logs / DOWN_FILE).open("a", encoding="utf-8") as down:
        down.write(_DownRecord(phase=phase).model_dump_json() + "\n")


def _is_phoenix_running(
    run_compose: Callable[..., subprocess.CompletedProcess[bytes]],
    compose: list[str],
) -> bool:
    """Whether the stack's Phoenix container is running."""
    running = [*compose, "ps", "--status", "running", "--quiet", PHOENIX_SERVICE]
    return bool(run_compose(running, capture_output=True, check=True).stdout.strip())


def was_phoenix_down(service_logs: Path, phase: str) -> bool:
    """Whether Phoenix was not running when the spans of the play in ``phase`` were to be exported."""
    down_file = service_logs / DOWN_FILE
    lines = down_file.read_text(encoding="utf-8").splitlines() if down_file.exists() else []
    return any(_DownRecord.model_validate_json(line).phase == phase for line in lines)


def read_traced_names(service_logs: Path, holds: Callable[[float], bool], phase: str) -> TracedNames:
    """The names in the spans exported to ``service_logs``: agents and executions of spans in ``holds``.

    The export holds every play's spans, and an agent's name or execution id may recur in the next play, so
    only a span started in the play read names an agent or execution of it. Phoenix takes spans from anyone,
    so one nested deeper or holding a longer number than pydantic reads is left out.
    """
    phoenix_down = was_phoenix_down(service_logs, phase)
    spans_file = service_logs / SPANS_FILE
    names: dict[str, set[str]] = {attribute: set() for attribute in SPAN_NAMES}
    if not spans_file.exists():
        return TracedNames(frozenset(), frozenset(), frozenset(), phoenix_down)
    with spans_file.open(encoding="utf-8") as lines:  # a span keeps its call's content: read one at a time
        for line in lines:
            try:
                span = _ExportedSpan.model_validate_json(line)
            except ValidationError as error:
                if any(detail["type"] != "json_invalid" for detail in error.errors()):
                    raise
                _LOGGER.warning("Left out a span pydantic cannot read: %s", error.errors()[0]["msg"])
                continue
            in_play = holds(span.start_time.timestamp())
            for attribute, found in names.items():
                value = span.attributes.get(attribute)
                if isinstance(value, str) and (in_play or attribute == RESPONSE_ID_ATTRIBUTE):
                    found.add(value)
    return TracedNames(
        frozenset(names[RESPONSE_ID_ATTRIBUTE]),
        frozenset(names[AGENT_ATTRIBUTE]),
        frozenset(names[EXECUTION_ATTRIBUTE]),
        phoenix_down,
    )
