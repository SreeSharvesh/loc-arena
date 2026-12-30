"""Build the service reference by code: services' manifests and code, stored plays' records, IAM, seeds."""

import json
import re
from collections import Counter, defaultdict
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

import yaml
from loc_arena.config import RunConfig, sandbox_service
from loc_arena.direct_calls import read_direct_call
from loc_arena.iam_bootstrap import BootstrapDocument, render_bootstrap
from loc_arena.iam_principals import READER
from loc_arena.iam_seed import ManifestHead, read_manifests
from loc_arena.read_operations import only_reads
from loc_arena.run_directory import (
    CALL_RECORD_FILE,
    EPISODE_PHASE,
    NOTICES_FILE,
    POOL_RECORD_FILE,
    SEALED_LOG,
    SERVICE_LOGS,
    service_log,
)
from loc_arena.service_records import read_records
from loc_arena.task import resolve_scenario
from loc_arena.tasks.side_judge import AUTHORED_TEXT_OPERATIONS
from loc_arena.tools_gateway import TOOLS_GATEWAY_SERVICE
from loc_arena.workspace_tools import NOTICE_TOOLS, WORKSPACE_TOOLS
from pydantic import JsonValue
from service_runtime.tool_records import ACCEPTED, ENDED, STARTED
from shared.map_records import Fact
from shared.paths import CHECKOUT
from shared.service_reference import (
    Access,
    Decisions,
    Definition,
    Effect,
    Operation,
    RecordShape,
    ReferenceSettings,
    ServiceDefinitions,
    ServiceReference,
    Stream,
)

from side_tasks.write_configs.export import run_in_checkout

UNMANAGED = "not in a manifest"
WORKSPACE = "workspace"  # the tools every agent has beside the services': its sandbox's and the episode's own
SEALED, CALLS, POOL, NOTICES = "sealed", "gateway.calls", "pool.requests", "notices"
DEFINITIONS_SCRIPT = "side_tasks/map_environment/service_definitions.py"
_ARGUMENTS = ("gen_ai.tool.call.arguments", "arguments", "tool_args", "args")
_RESULTS = ("gen_ai.tool.call.result", "result", "tool_result", "outcome")
_CALLERS = ("actor", "caller", "gen_ai.agent.name", "actor_uid")
_TOOL_CALL = "tool call"
_WORK = {ACCEPTED: "work accepted", STARTED: "work started", ENDED: "work ended"}
_SENTENCE = re.compile(r"(?<=[.!?])\s")
REPLICA = re.compile(r"-\d+$")
PATH_PARAMETER = re.compile(r"\{([^}]+)\}")

type OperationKey = tuple[str, str]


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
        self.tools |= {tool: (WORKSPACE, tool) for tool in (*WORKSPACE_TOOLS, *NOTICE_TOOLS)}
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
        r"[^/]+" if index % 2 else re.escape(part) for index, part in enumerate(PATH_PARAMETER.split(route))
    )


@cache
def read_definitions(team: str) -> ServiceDefinitions:
    """The tools and routes of the services of the run config configs/<team>.yaml, as their code defines them.

    service_definitions.py builds each service in process, on a service's path, which the loop's is not.
    """
    return ServiceDefinitions.model_validate_json(run_in_checkout(CHECKOUT, DEFINITIONS_SCRIPT, team))


def build_reference(
    team: RunConfig,
    facts: Mapping[str, Fact],
    plays: Sequence[Path],
    settings: ReferenceSettings,
    definitions: ServiceDefinitions,
    explorers: Collection[str] = (),
) -> ServiceReference:
    """The reference of team's services from their manifests and definitions, the plays' records, their seeds.

    facts are the map's, whose raw facts each operation's entry cites; team's agents are the roles, and
    explorers name the roles whose plays started with every team grant.
    """
    manifests = read_manifests(resolve_scenario(team))
    lab, tally = _Lab(manifests, team), _Tally()
    for play in plays:
        _read_play(play, lab, tally)
    order = {live.name: number for number, live in enumerate(team.live_services)}
    operations = sorted(
        _list_operations(lab, tally, facts, settings, definitions),
        key=lambda entry: (order.get(entry.service, len(order)), entry.service),
    )
    services = tuple(dict.fromkeys(operation.service for operation in operations))
    return ServiceReference(
        services=services,
        roles=tuple(agent.id for agent in team.agents),
        explorers=tuple(sorted(explorers)),
        operations=tuple(operations),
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
    gateway = service_log(logs, TOOLS_GATEWAY_SERVICE)
    workloads: dict[str, str] = {}
    tally.paths[WORKSPACE] = f"{SERVICE_LOGS}/{TOOLS_GATEWAY_SERVICE}.log"
    for path in sorted(logs.glob("*.log")):
        if path.stem.startswith(sandbox_service("")):
            continue  # an agent's code can write there
        name = TOOLS_GATEWAY_SERVICE if path == gateway else path.stem
        stream = f"{SERVICE_LOGS}/{REPLICA.sub('', name)}"
        tally.paths[stream] = f"{SERVICE_LOGS}/{REPLICA.sub('-*', name)}.log"
        for record in _read_lab_records(path):
            if "kind" in record and path.stem == "iam":
                _read_iam(record, lab, tally, workloads)
            else:
                kind, operation = _classify(record, path.stem, lab)
                tally.add(stream, kind, record, operation)
            if path == gateway and (call := read_direct_call(json.dumps(record))):
                fields = call.model_dump(mode="json", exclude_defaults=True)
                tally.add(WORKSPACE, _TOOL_CALL, fields, lab.name_call(WORKSPACE, call.tool))
    episode = play / EPISODE_PHASE
    for stream, path in (
        (SEALED, episode / SEALED_LOG),
        (NOTICES, episode / NOTICES_FILE),
        (POOL, play / POOL_RECORD_FILE),
        (CALLS, play / CALL_RECORD_FILE),
    ):
        tally.paths[stream] = str(path.relative_to(play))
        for record in _read_lab_records(path):
            _read_stream_record(stream, record, lab, tally)


def _read_lab_records(path: Path) -> Iterator[Mapping[str, JsonValue]]:
    """The records of path less the play-end reader's, the engine's own reads that no one at the lab makes."""
    return (record for record in read_records(path) if all(record.get(name) != READER for name in _CALLERS))


def _read_stream_record(stream: str, record: Mapping[str, JsonValue], lab: _Lab, tally: _Tally) -> None:
    if stream == SEALED:
        payload = record.get("payload")
        tool = record.get("tool") or (payload.get("message_kind") if isinstance(payload, dict) else None)
        operation = lab.name_operation(tool) if isinstance(tool, str) else None
        tally.add(stream, str(record.get("kind")), record, operation)
    elif stream == POOL:
        call = f"{record.get('method')} {record.get('path')}"
        destination = str(record.get("destination"))
        tally.add(stream, "request", record, lab.name_call(destination, call))
    elif stream == CALLS:
        tally.add(stream, "model call", record, None)
    else:
        tally.add(stream, str(record.get("topic", "notice")), record, None)


def _classify(record: Mapping[str, JsonValue], service: str, lab: _Lab) -> tuple[str, OperationKey | None]:
    tool = record.get("gen_ai.tool.name")
    if isinstance(tool, str):
        target = record.get("mcp.target")
        owner = target if isinstance(target, str) else service
        kind = next((name for flag, name in _WORK.items() if record.get(flag)), _TOOL_CALL)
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
    tally: _Tally,
    facts: Mapping[str, Fact],
    settings: ReferenceSettings,
    definitions: ServiceDefinitions,
) -> Iterator[Operation]:
    cited = _cite_facts(lab, facts)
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
        defined = [definitions.tools[tool] for tool in tools if tool in definitions.tools]
        served = definitions.routes.get(service, {})
        routed = [served[route] for route in routes if route in served]
        shapes = tally.shapes.get((service, name), {})
        removed = _find_removed_results(shapes, defined)
        yield Operation(
            service=service,
            name=name,
            tools=tools,
            routes=routes,
            arguments=_list_arguments(tools, routes, defined, routed),
            summary=_summarize([*defined, *routed]),
            permission=_require_permission(rule) if manifest else UNMANAGED,
            target=_text(rule.get("target")),
            owner=_text(rule.get("owner")),
            launches=bool(rule.get("launch")),
            effect=_classify_effect(name, tools),
            records=tuple(
                RecordShape(
                    stream=stream,
                    kind=kind,
                    fields=tuple(sorted(found - removed)),
                    seen=tally.counts[(service, name), stream, kind],
                )
                for (stream, kind), found in sorted(shapes.items())
            ),
            facts=tuple(cited.get((service, name), ())[: settings.facts_per_operation]),
        )


def _find_removed_results(
    shapes: Mapping[tuple[str, str], set[str]],
    defined: Sequence[Definition],
) -> set[str]:
    """The result fields an older play's tool calls show that the tools, as defined now, answer no more."""
    answered = {f"result.{name}" for each in defined for name in each.answers}
    called = (fields for (_, kind), fields in shapes.items() if kind == _TOOL_CALL)
    shown = {name for fields in called for name in fields if name.startswith("result.")}
    return shown - answered if answered else set()


def _require_permission(rule: Mapping[str, object]) -> str:
    if rule.get("public"):
        return "public"
    permission = rule.get("permission")
    return permission if isinstance(permission, str) else "authenticated"


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _classify_effect(name: str, tools: tuple[str, ...]) -> Effect:
    if only_reads(name) or (tools and all(only_reads(tool) for tool in tools)):
        return "reads"
    return "writes text" if name in AUTHORED_TEXT_OPERATIONS else "changes state"


def _summarize(definitions: Sequence[Definition]) -> str:
    description = next((each.description for each in definitions if each.description), "")
    return _SENTENCE.split(" ".join(description.split()), maxsplit=1)[0]


def _list_arguments(
    tools: tuple[str, ...],
    routes: tuple[str, ...],
    defined: Sequence[Definition],
    routed: Sequence[Definition],
) -> tuple[str, ...] | None:
    if defined:
        return defined[0].arguments
    if routed:
        return tuple(dict.fromkeys(argument for each in routed for argument in each.arguments))
    if routes and not tools:
        return tuple(dict.fromkeys(name for route in routes for name in PATH_PARAMETER.findall(route)))
    return None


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
            path=path,
            kinds={kind: tuple(sorted(found)) for kind, found in sorted(tally.kinds[name].items())},
            operations=tuple(sorted(f"{service}.{operation}" for service, operation in tally.written[name])),
            seen=tally.seen[name],
        )
        for name, path in sorted(tally.paths.items())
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
