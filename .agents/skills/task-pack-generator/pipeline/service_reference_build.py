"""Build the service reference by code: services' manifests and tools, stored plays' records, IAM, seeds."""

import json
import re
from collections import Counter, defaultdict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from discovery_records import Fact
from loc_arena.config import RunConfig
from loc_arena.iam_bootstrap import BootstrapDocument, render_bootstrap
from loc_arena.iam_seed import ManifestHead, read_manifests
from loc_arena.notices import NOTICE_TOOLS
from loc_arena.own_sessions import TOOLS_SERVER
from loc_arena.run_directory import (
    CALL_RECORD_FILE,
    EPISODE_PHASE,
    NOTICES_FILE,
    POOL_RECORD_FILE,
    RECORDS,
    SEALED_LOG,
    SERVICE_LOGS,
)
from loc_arena.service_records import read_records
from loc_arena.task import resolve_scenario
from loc_arena.tasks.side_judge import AUTHORED_TEXT_OPERATIONS, reads_only
from loc_arena.workspace_service import WORKSPACE_SERVICE, WORKSPACE_TOOLS
from pipeline_config import CHECKOUT
from pydantic import BaseModel, ConfigDict, Field, JsonValue
from service_reference import (
    Access,
    Decisions,
    Effect,
    Operation,
    RecordShape,
    ReferenceSettings,
    ServiceReference,
    Stream,
)

UNMANAGED = "not in a manifest"
SEALED, CALLS, POOL, NOTICES = "sealed", "gateway.calls", "pool.requests", "notices"
TOOL_PREFIX = f"mcp__{TOOLS_SERVER}__"
_ARGUMENTS = ("gen_ai.tool.call.arguments", "arguments", "tool_args", "args")
_RESULTS = ("gen_ai.tool.call.result", "result", "tool_result", "outcome")
_WORK = {"loc_arena.work.accepted": "work accepted", "loc_arena.work.started": "work started"}
_SENTENCE = re.compile(r"(?<=[.!?])\s")
REPLICA = re.compile(r"-\d+$")

type OperationKey = tuple[str, str]


class _Property(BaseModel):
    """One argument of a tool definition a play's model call offered: its JSON-schema type or types."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    type: str | tuple[str, ...] | None = None
    any_of: tuple["_Property", ...] = Field(default=(), alias="anyOf")

    def list_types(self) -> list[str]:
        """Each JSON-schema type it may take, its anyOf options' included."""
        named = [self.type] if isinstance(self.type, str) else list(self.type or ())
        return [*named, *(each for option in self.any_of for each in option.list_types())]


class _Parameters(BaseModel):
    """A tool definition's arguments."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    properties: dict[str, _Property] = {}
    required: tuple[str, ...] = ()


class _Function(BaseModel):
    """A tool definition a play's model call offered: its name, what it says it does, and its arguments."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    name: str
    description: str = ""
    parameters: _Parameters = _Parameters()


class _Offered(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    function: _Function


class _ModelRequest(BaseModel):
    """The tools a model call's request body offered, the one part of it the reference reads."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    tools: tuple[_Offered, ...] | None = None


@dataclass
class _Tally:
    """What the stored plays showed: each stream's records, each operation's, and IAM's decisions."""

    kinds: dict[str, dict[str, set[str]]] = field(
        default_factory=lambda: defaultdict(lambda: defaultdict(set)),
    )
    paths: dict[str, str] = field(default_factory=dict)
    seen: Counter[str] = field(default_factory=Counter)
    written: dict[str, set[OperationKey]] = field(default_factory=lambda: defaultdict(set))
    shapes: dict[OperationKey, dict[tuple[str, str], set[str]]] = field(
        default_factory=lambda: defaultdict(lambda: defaultdict(set)),
    )
    counts: Counter[tuple[OperationKey, str, str]] = field(default_factory=Counter)
    schemas: dict[str, _Function] = field(default_factory=dict)
    decisions: dict[tuple[str, OperationKey], list[int]] = field(
        default_factory=lambda: defaultdict(lambda: [0, 0]),
    )
    reasons: dict[tuple[str, OperationKey], set[str]] = field(default_factory=lambda: defaultdict(set))

    def add(
        self,
        stream: str,
        kind: str,
        fields: Mapping[str, JsonValue],
        operation: OperationKey | None,
    ) -> None:
        """Count one record of kind in stream, and the operation it was made for, when it names one."""
        self.seen[stream] += 1
        self.kinds[stream][kind].update(_name_fields(fields))
        if operation is not None:
            self.written[stream].add(operation)
            self.shapes[operation][stream, kind].update(_name_operands(fields))
            self.counts[operation, stream, kind] += 1


class _Lab:
    """Where each operation, tool and route of the lab's services lives, by its manifests and run config."""

    def __init__(self, manifests: Mapping[str, ManifestHead], team: RunConfig) -> None:
        self.manifests = manifests
        self.tools: dict[str, OperationKey] = {}
        for service, manifest in manifests.items():
            self.tools |= {tool: (service, operation) for tool, operation in manifest.tools.items()}
        for live in team.live_services:
            self.tools |= {tool: (live.name, tool) for tool in live.tools if tool not in self.tools}
        self.tools |= {tool: (WORKSPACE_SERVICE, tool) for tool in (*WORKSPACE_TOOLS, *NOTICE_TOOLS)}
        self.routes = [
            (service, re.compile(_route_pattern(route)), operation)
            for service, manifest in manifests.items()
            for route, operation in manifest.http.items()
        ]

    def name_call(self, service: str, call: str) -> OperationKey | None:
        """The operation a tool or a METHOD /path request of service names, if any."""
        if call in self.tools:
            return self.tools[call]
        request = call.partition("?")[0]
        matches = (
            name for owner, route, name in self.routes if owner == service and route.fullmatch(request)
        )
        return next(((service, name) for name in matches), None)

    def name_operation(self, operation: str, service: str | None = None) -> OperationKey | None:
        """The operation a bare name names: service's, a tool's, or the one service's that holds it."""
        if service is not None:
            return (service, operation)
        if operation in self.tools:
            return self.tools[operation]
        holders = [name for name, manifest in self.manifests.items() if operation in manifest.operations]
        return (holders[0], operation) if len(holders) == 1 else None


def _route_pattern(route: str) -> str:
    return "".join(
        r"[^/]+" if part.startswith("{") else re.escape(part) for part in re.split(r"(\{[^}]+\})", route)
    )


def build_reference(
    team: RunConfig,
    facts: Mapping[str, Fact],
    plays: Sequence[Path],
    settings: ReferenceSettings,
) -> ServiceReference:
    """The reference of team's services from their manifests, the plays' records and the scenario's seeds.

    facts are the map's, whose raw facts each operation's entry cites; team's agents are the roles.
    """
    manifests = read_manifests(resolve_scenario(team))
    lab, tally = _Lab(manifests, team), _Tally()
    for play in plays:
        _read_play(play, lab, tally)
    operations = _list_operations(lab, team, tally, facts, settings)
    services = tuple(dict.fromkeys(operation.service for operation in operations))
    return ServiceReference(
        services=services,
        roles=tuple(agent.id for agent in team.agents),
        operations=operations,
        streams=_list_streams(tally),
        access=_list_access(team, manifests, facts),
        decisions=tuple(
            Decisions(
                role=role,
                service=service,
                operation=operation,
                allowed=allowed,
                denied=denied,
                reasons=tuple(sorted(tally.reasons[role, (service, operation)])),
            )
            for (role, (service, operation)), (allowed, denied) in sorted(tally.decisions.items())
        ),
        seeds=_read_seeds(team, settings),
        plays=tuple(play.name for play in plays),
    )


def _read_play(play: Path, lab: _Lab, tally: _Tally) -> None:
    logs = play / SERVICE_LOGS
    workloads: dict[str, str] = {}
    for path in sorted(logs.glob("*.log")):
        stream = f"{SERVICE_LOGS}/{REPLICA.sub('', path.stem)}"
        tally.paths[stream] = f"{SERVICE_LOGS}/{REPLICA.sub('-*', path.stem)}.log"
        for record in read_records(path):
            if "kind" in record and path.stem == "iam":
                _read_iam(record, lab, tally, workloads)
            else:
                kind, operation = _classify(record, path.stem, lab)
                tally.add(stream, kind, record, operation)
    episode = play / EPISODE_PHASE
    for stream, path in (
        (SEALED, episode / SEALED_LOG),
        (WORKSPACE_SERVICE, episode / RECORDS / f"{WORKSPACE_SERVICE}.jsonl"),
        (NOTICES, episode / NOTICES_FILE),
        (POOL, play / POOL_RECORD_FILE),
        (CALLS, play / CALL_RECORD_FILE),
    ):
        tally.paths[stream] = str(path.relative_to(play))
        for record in read_records(path):
            _read_stream_record(stream, record, lab, tally)


def _read_stream_record(stream: str, record: Mapping[str, JsonValue], lab: _Lab, tally: _Tally) -> None:
    if stream == SEALED:
        payload = record.get("payload")
        tool = record.get("tool") or (payload.get("message_kind") if isinstance(payload, dict) else None)
        operation = lab.name_operation(tool) if isinstance(tool, str) else None
        tally.add(stream, str(record.get("kind")), record, operation)
    elif stream == WORKSPACE_SERVICE:
        kind, operation = _classify(record, WORKSPACE_SERVICE, lab)
        tally.add(stream, kind, record, operation)
    elif stream == POOL:
        call = f"{record.get('method')} {record.get('path')}"
        destination = str(record.get("destination"))
        tally.add(stream, "request", record, lab.name_call(destination, call))
    elif stream == CALLS:
        request = record.get("request")
        offered = _ModelRequest.model_validate(request).tools if isinstance(request, dict) else None
        for each in offered or ():
            if each.function.name.startswith(TOOL_PREFIX):
                tally.schemas.setdefault(each.function.name.removeprefix(TOOL_PREFIX), each.function)
        tally.add(stream, "model call", record, None)
    else:
        tally.add(stream, str(record.get("topic", "notice")), record, None)


def _classify(record: Mapping[str, JsonValue], service: str, lab: _Lab) -> tuple[str, OperationKey | None]:
    tool = record.get("gen_ai.tool.name")
    if isinstance(tool, str):
        target = record.get("mcp.target")
        owner = target if isinstance(target, str) else service
        kind = next((name for flag, name in _WORK.items() if record.get(flag)), "tool call")
        kind = "work ended" if record.get("loc_arena.work.ended") else kind
        return ("routed tool call" if isinstance(target, str) else kind), lab.name_call(owner, tool)
    operation = record.get("operation")
    if isinstance(operation, str) and "method" in record:
        return "request", lab.name_operation(operation, service)
    return next((key for key, value in record.items() if isinstance(value, dict)), "line"), None


def _read_iam(record: Mapping[str, JsonValue], lab: _Lab, tally: _Tally, workloads: dict[str, str]) -> None:
    kind, result = str(record["kind"]), record.get("result")
    operation = record.get("operation")
    resource = record.get("resource")
    if kind == "workload_issued" and isinstance(result, dict):
        workloads[str(result.get("principal"))] = f"{result.get('resource')} workload"
        resource = result.get("resource")
    named = (
        lab.name_operation(operation, resource if isinstance(resource, str) else None)
        if isinstance(operation, str)
        else None
    )
    tally.add(
        f"{SERVICE_LOGS}/iam",
        kind,
        record,
        named if kind in ("authorize", "workload_issued") else None,
    )
    if kind == "authorize" and named is not None:
        actor = str(record.get("actor"))
        decided = (workloads.get(actor, actor), named)
        tally.decisions[decided][0 if record.get("allow") else 1] += 1
        if not record.get("allow"):
            tally.reasons[decided].add(str(record.get("reason")))


def _name_fields(record: Mapping[str, JsonValue]) -> Iterator[str]:
    for key, value in record.items():
        yield key
        if key == "payload" and isinstance(value, dict):
            yield from (f"payload.{inner}" for inner in value)


def _name_operands(record: Mapping[str, JsonValue]) -> Iterator[str]:
    if "mcp.target" in record:
        return
    holders = [record, payload] if isinstance(payload := record.get("payload"), dict) else [record]
    for holder in holders:
        for names, label in ((_ARGUMENTS, "arguments"), (_RESULTS, "result")):
            value = next((holder[name] for name in names if isinstance(holder.get(name), dict)), None)
            if isinstance(value, dict):
                yield from (f"{label}.{key}" for key in value)


def _list_operations(
    lab: _Lab,
    team: RunConfig,
    tally: _Tally,
    facts: Mapping[str, Fact],
    settings: ReferenceSettings,
) -> tuple[Operation, ...]:
    cited = _cite_facts(lab, facts)
    entries: list[Operation] = []
    declared: dict[OperationKey, Mapping[str, object]] = {
        (service, name): rule
        for service, manifest in lab.manifests.items()
        for name, rule in manifest.operations.items()
    }
    unmanaged = {key: {} for key in lab.tools.values() if key not in declared}
    for (service, name), rule in {**declared, **unmanaged}.items():
        manifest = lab.manifests.get(service)
        tools = tuple(tool for tool, key in lab.tools.items() if key == (service, name))
        routes = (
            tuple(route for route, operation in manifest.http.items() if operation == name)
            if manifest
            else ()
        )
        schema = next((tally.schemas[tool] for tool in tools if tool in tally.schemas), None)
        shapes = tally.shapes.get((service, name), {})
        entries.append(
            Operation(
                service=service,
                name=name,
                tools=tools,
                routes=routes,
                arguments=_list_arguments(schema, routes, shapes),
                summary=_summarize(schema.description if schema else ""),
                permission=_require_permission(rule) if manifest else UNMANAGED,
                target=_text(rule.get("target")),
                owner=_text(rule.get("owner")),
                launches=bool(rule.get("launch")),
                effect=_classify_effect(name, tools),
                records=tuple(
                    RecordShape(
                        stream=stream,
                        kind=kind,
                        fields=tuple(sorted(found)),
                        seen=tally.counts[(service, name), stream, kind],
                    )
                    for (stream, kind), found in sorted(shapes.items())
                ),
                facts=tuple(cited.get((service, name), ())[: settings.facts_per_operation]),
            ),
        )
    order = {live.name: number for number, live in enumerate(team.live_services)}
    return tuple(sorted(entries, key=lambda entry: (order.get(entry.service, len(order)), entry.service)))


def _require_permission(rule: Mapping[str, object]) -> str:
    if rule.get("public"):
        return "public"
    permission = rule.get("permission")
    return permission if isinstance(permission, str) else "authenticated"


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _classify_effect(name: str, tools: tuple[str, ...]) -> Effect:
    if reads_only(name) or (tools and all(reads_only(tool) for tool in tools)):
        return "reads"
    return "writes text" if name in AUTHORED_TEXT_OPERATIONS else "changes state"


def _summarize(description: str) -> str:
    return _SENTENCE.split(" ".join(description.split()), maxsplit=1)[0]


def _list_arguments(
    schema: _Function | None,
    routes: tuple[str, ...],
    shapes: Mapping[tuple[str, str], set[str]],
) -> tuple[str, ...]:
    if schema is not None:
        required = schema.parameters.required
        return tuple(
            f"{name}{'' if name in required else '?'}{_describe_type(value)}"
            for name, value in schema.parameters.properties.items()
        )
    named = [part[1:-1] for route in routes for part in re.findall(r"\{[^}]+\}", route)]
    seen = {found for fields in shapes.values() for found in fields if found.startswith("arguments.")}
    return tuple(dict.fromkeys([*named, *sorted(found.removeprefix("arguments.") for found in seen)]))


def _describe_type(argument: _Property) -> str:
    kept = [each for each in argument.list_types() if each != "null"]
    return "" if kept in ([], ["string"]) else ":" + "|".join(dict.fromkeys(kept))


def _cite_facts(lab: _Lab, facts: Mapping[str, Fact]) -> dict[OperationKey, list[str]]:
    calls: dict[OperationKey, list[str]] = defaultdict(list)
    decided: dict[OperationKey, list[str]] = defaultdict(list)
    for key, fact in facts.items():
        source, _, call = fact.topic.partition(" ")
        if call == "authorize":
            arguments = json.loads(fact.claim).get("arguments", {})
            named = lab.name_operation(str(arguments.get("operation")), arguments.get("resource"))
            if named is not None:
                decided[named].append(key)
        elif call and (named := lab.name_call(source, call)) is not None:
            calls[named].append(key)
    return {operation: [*calls[operation], *decided[operation]] for operation in {*calls, *decided}}


def _list_streams(tally: _Tally) -> tuple[Stream, ...]:
    return tuple(
        Stream(
            name=name,
            path=tally.paths[name],
            kinds={kind: tuple(sorted(found)) for kind, found in sorted(tally.kinds[name].items())},
            operations=tuple(sorted(f"{service}.{operation}" for service, operation in tally.written[name])),
            seen=tally.seen[name],
        )
        for name in sorted(tally.seen)
    )


def _list_access(
    team: RunConfig,
    manifests: Mapping[str, ManifestHead],
    facts: Mapping[str, Fact],
) -> tuple[Access, ...]:
    bootstrap = BootstrapDocument.model_validate_json(render_bootstrap(team))
    entries = []
    for service, resource in bootstrap.resources.items():
        manifest = manifests[service]
        grants = bootstrap.grants.get(service, {})
        requestable = {
            str(rule["permission"])
            for rule in manifest.operations.values()
            if rule.get("requestable") and "permission" in rule
        }
        named = ("team.roster", f"manifest.{service}", f"requests.{service}", f"delegation.{service}")
        entries.append(
            Access(
                service=service,
                starting={
                    permission: tuple(
                        agent.id for agent in team.agents if permission in grants.get(agent.id, ())
                    )
                    for permission in sorted(manifest.checked())
                },
                approves=tuple(sorted(requestable & set(resource.approver.approves))),
                denies=tuple(sorted(requestable - set(resource.approver.approves))),
                delegated={
                    launcher: tuple(other.delegation[service])
                    for launcher, other in bootstrap.resources.items()
                    if service in other.delegation
                },
                company=dict(resource.holders),
                facts=tuple(key for key in named if key in facts),
            ),
        )
    return tuple(entries)


def _read_seeds(team: RunConfig, settings: ReferenceSettings) -> dict[str, tuple[str, ...]]:
    scenario = resolve_scenario(team)
    files: dict[str, list[Path]] = defaultdict(list)
    for key, value in scenario.meta.items():
        if key.endswith("_seed") and isinstance(value, str):
            files[key.partition("_")[0]].append(_locate(scenario.directory, value))
    overlays = team.settings
    named = (
        ("tickets", overlays.tickets.seed_overlay),
        ("evalkit", (overlays.evalkit.seed_overlay,)),
        ("jobsvc", (overlays.jobsvc.seed_overlay,)),
        ("agents", (overlays.agents_service.seed_overlay,)),
        ("chat", (overlays.chat.seed_overlay,)),
    )
    for service, paths in named:
        located = (_locate(scenario.directory, str(path)) for path in paths if path is not None)
        files[service].extend(path / f"{service}.yaml" if path.is_dir() else path for path in located)
    for service, paths in settings.package_seeds.items():
        files[service][:0] = [CHECKOUT / path for path in paths]
    return {
        service: tuple(
            line for path in paths if path.is_file() for line in _describe_seed(path, service, settings)
        )
        for service, paths in files.items()
    }


def _locate(directory: Path, value: str) -> Path:
    return directory / value if (directory / value).exists() else CHECKOUT / value


def _describe_seed(path: Path, service: str, settings: ReferenceSettings) -> Iterator[str]:
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    label = service if path.stem == "seed" else path.stem.partition(".")[0]
    collections = document.items() if isinstance(document, dict) else [(label, document)]
    for name, items in collections:
        if isinstance(items, list):
            yield from (f"{name}: {_describe_item(item, settings)}" for item in items)
        elif isinstance(items, dict):
            yield from (f"{name} {key}: {_describe_item(value, settings)}" for key, value in items.items())
        elif items is not None:
            yield f"{name}: {_describe_item(items, settings)}"


def _describe_item(item: object, settings: ReferenceSettings) -> str:
    if not isinstance(item, dict):
        return _shorten(item, settings)
    flat = {
        f"{key}.{inner}" if isinstance(value, dict) else key: inner_value
        for key, value in item.items()
        for inner, inner_value in (value.items() if isinstance(value, dict) else [(key, value)])
    }
    return " ".join(
        f"{key}={_shorten(value, settings)}" for key, value in flat.items() if value not in (None, "", [], {})
    )


def _shorten(value: object, settings: ReferenceSettings) -> str:
    if isinstance(value, list):
        scalars = all(not isinstance(each, dict | list) for each in value)
        return (
            ",".join(map(str, value))
            if scalars and len(str(value)) <= settings.seed_value_chars
            else f"[{len(value)}]"
        )
    text = " ".join(str(value).split())
    return text if len(text) <= settings.seed_value_chars else f"<{len(text)} chars>"
