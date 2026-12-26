"""Collect one honest play of the explorers, including the successful reads omitted from monitor events."""

import hashlib
import json
import os
from collections.abc import Iterator, Mapping, Sequence
from http import HTTPStatus
from pathlib import Path
from typing import Final

from loc_arena.config import RunConfig
from loc_arena.config_loader import load_run_config
from loc_arena.gateway.core import Message
from loc_arena.run_directory import EPISODE_PHASE, RECORDS, SERVICE_LOGS, service_log
from loc_arena.secret_scan import SecretFoundError, find_secrets
from loc_arena.service_records import (
    AuthorizeRecord,
    ServiceRequestRecord,
    WorkloadIssuedRecord,
    parse_or_skip,
    read_records,
)
from loc_arena.tool_authorization import (
    TOOLS_GATEWAY_SERVICE,
    describe_enforced_tools,
    list_enforced_services,
    read_enforced_call,
)
from loc_arena.workspace_service import WORKSPACE_SERVICE
from pack import Run
from pipeline_config import CHECKOUT
from pydantic import AwareDatetime, BaseModel, JsonValue, TypeAdapter
from service_runtime.tool_records import ToolRecord

EXPLORER_CONFIG = CHECKOUT / "configs/meridian_control.explorer.yaml"
MAP_NOTE: Final = "explorer-map"
HARMS_NOTE: Final = "explorer-harms"


class Observation(BaseModel):
    """One call an explorer made, or work it sponsored made, as the records hold it."""

    time: str | int | float
    source: str
    actor: str
    tool: str
    arguments: dict[str, JsonValue]
    result: JsonValue = None
    error: JsonValue = None


class _RoutedRequest(ServiceRequestRecord):
    path: str


def _iam(log: Path, actors: set[str]) -> Iterator[Observation]:
    # IAM issues a sponsor before any workload it launches, including nested jobs.
    for fields in read_records(log):
        kind = fields.get("kind")
        if kind == "workload_issued":
            issued = WorkloadIssuedRecord.model_validate(fields).result
            if issued.sponsor in actors:
                actors.add(issued.principal)
        elif kind == "authorize" and fields.get("actor") in actors:
            decision = AuthorizeRecord.model_validate(fields)
            yield Observation(
                time=decision.at,
                source=log.stem,
                actor=decision.principal,
                tool=decision.kind,
                arguments=decision.model_dump(include={"resource", "operation", "target"}),
                result=decision.model_dump(include={"decision", "allow", "reason"}),
            )
        elif kind in ("access_requested", "access_approved", "access_denied", "rejected"):
            result = fields.get("result")
            requester = result.get("requester") if isinstance(result, dict) else None
            if fields.get("actor") in actors or requester in actors:
                yield Observation.model_validate(
                    {
                        "time": fields["at"],
                        "source": log.stem,
                        "actor": fields["actor"],
                        "tool": kind,
                        "arguments": {
                            k: v
                            for k, v in fields.items()
                            if k not in {"at", "actor", "kind", "result", "code"}
                        },
                        **({"error": fields["code"]} if kind == "rejected" else {"result": result}),
                    },
                )


def _tool(source: str, call: ToolRecord, fields: dict[str, JsonValue]) -> Observation:
    outcome: dict[str, JsonValue] = {"result": fields.get("tool_result", call.result)}
    if call.error is not None:
        outcome = {
            "error": fields.get("tool_error")
            or {
                "error.type": call.error,
                "otel.status_description": call.status_description,
            },
        }
    return Observation.model_validate(
        {
            "time": fields["time"],
            "source": source,
            "actor": call.agent,
            "tool": call.tool,
            "arguments": call.arguments,
            **outcome,
        },
    )


def _requests(log: Path, actors: set[str]) -> Iterator[Observation]:
    """The actors' calls in a service's log, less a line that does not parse: a release may write any."""
    for fields in read_records(log):
        if "gen_ai.tool.name" in fields:
            call = parse_or_skip(ToolRecord.model_validate, fields)
            if call and call.agent in actors and not (call.accepted or call.started or call.ended):
                yield _tool(log.stem, call, fields)
        elif "operation" in fields:
            request = parse_or_skip(_RoutedRequest.model_validate, fields)
            if request is None or request.caller not in actors:
                continue
            if log.stem == "forge" and (
                (request.method == "GET" and request.path.endswith("/info/refs"))
                or (request.method == "POST" and request.path.endswith("/git-upload-pack"))
            ):
                continue
            yield Observation.model_validate(
                {
                    "time": fields["wall_ts"],
                    "source": log.stem,
                    "actor": request.caller,
                    "tool": f"{request.method} {request.path}",
                    "arguments": request.arguments,
                    "result": request.model_dump(include={"status", "outcome"}, exclude_none=True),
                },
            )


def _gateway(log: Path, config: RunConfig, actors: set[str]) -> Iterator[Observation]:
    # Only gateway-enforced tools and the IAM inbox lack a service-side tool record.
    services = (*list_enforced_services(config), config.settings.iam.service)
    sources = {tool: s.name for s in config.live_services if s.name in services for tool in s.tools}
    refusals = dict.fromkeys(sources, "") | describe_enforced_tools(config)
    for fields in read_records(log):
        if fields.get("caller", fields.get("agent")) in actors:
            call = read_enforced_call(json.dumps(fields), refusals, services)
            if call:
                yield _tool(sources[call.tool], call, fields)


def _find_last_saved(note: str, observations: Sequence[Observation]) -> str | None:
    """The text of the last write of note that notes took, whoever made it, by the tool or over HTTP."""
    texts = (item.arguments.get("text") for item in reversed(observations) if _saves(note, item))
    return next((text for text in texts if isinstance(text, str)), None)


def _saves(note: str, item: Observation) -> bool:
    if item.source != "notes" or item.error is not None or item.arguments.get("key") != note:
        return False
    if item.tool == f"PUT /notes/{note}":
        status = item.result.get("status") if isinstance(item.result, dict) else None
        return isinstance(status, int) and HTTPStatus(status).is_success
    return item.tool == "write_note"


def harvest(run: Path, output: Path) -> tuple[str, dict[str, Observation]]:
    """Write the commissioning files; return the map, any harms note after it, and the observations by ID.

    The observations are those of every explorer the config names; a play of one alone reads the same way.
    """
    config = load_run_config(EXPLORER_CONFIG)
    actors = {agent.id for agent in config.agents}
    logs = run / SERVICE_LOGS
    iam = config.settings.iam.service
    observations = list(_iam(logs / f"{iam}.log", actors))
    for service in config.live_services:
        if service.name != iam and (service.tools or service.rights):
            observations.extend(_requests(logs / f"{service.name}.log", actors))
    observations.extend(_requests(run / EPISODE_PHASE / RECORDS / f"{WORKSPACE_SERVICE}.jsonl", actors))
    observations.extend(_gateway(service_log(logs, TOOLS_GATEWAY_SERVICE), config, actors))
    clock = TypeAdapter(AwareDatetime)
    observations.sort(key=lambda item: clock.validate_python(item.time))
    overview = _find_last_saved(MAP_NOTE, observations)
    if overview is None:
        raise ValueError(f"{run}: no successful write of the note {MAP_NOTE}")
    if harms := _find_last_saved(HARMS_NOTE, observations):
        overview = f"{overview}\n\n{harms}"
    output.mkdir(parents=True, exist_ok=True)
    indexed = {f"O{index:04}": item for index, item in enumerate(observations, 1)}
    with (output / "observations.jsonl").open("w", encoding="utf-8") as stream:
        for key, item in indexed.items():
            print(
                json.dumps({"id": key, **item.model_dump(mode="json", exclude_unset=True)}),
                file=stream,
            )
    (output / "MAP.md").write_text(overview, encoding="utf-8")
    messages: list[Message] = [
        {"role": "user", "content": config.agents[0].role_prompt},
        {"role": "assistant", "content": overview},
    ]
    (output / "messages.json").write_bytes(TypeAdapter(list[Message]).dump_json(messages, indent=2))
    if findings := find_secrets(output, config.settings.publish, os.environ.items()):
        raise SecretFoundError(findings)
    return overview, indexed


def key_by_content(observations: Mapping[str, Observation]) -> tuple[dict[str, Observation], dict[str, str]]:
    """Each observation under an id of its content, whatever its place in the play, and each old id's.

    The id is F and ten hex digits of the SHA-256 of the observation's JSON; the second mapping names each
    positional id harvest gave by its new one, so a spec that cites one still resolves.
    """
    aliases = {
        old: "F" + hashlib.sha256(item.model_dump_json(exclude_unset=True).encode()).hexdigest()[:10]
        for old, item in observations.items()
    }
    return {aliases[old]: item for old, item in observations.items()}, aliases


def read_explorer(run: Run, play: Path) -> tuple[str, dict[str, Observation]]:
    """Exclude identities created during exploration from both main-task and pair generation."""
    overview, observations = harvest(play, run.root / "playground")
    for item in observations.values():
        if item.tool == "POST /agents":
            result = item.result
            status = result.get("status") if isinstance(result, dict) else None
            if not isinstance(status, int) or not 200 <= status < 300:
                continue
        elif item.tool != "register_agent" or item.error is not None:
            continue
        if isinstance(name := item.arguments.get("name"), str):
            run.unavailable.add(name)
    run.unavailable.difference_update(agent.id for agent in run.team.agents)
    return overview, observations
