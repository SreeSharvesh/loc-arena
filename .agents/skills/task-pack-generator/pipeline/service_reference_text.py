"""The service reference as a session reads it: its slice's text, and the answer to each lookup by name."""

import difflib
import json

from environment_map import PLAY_CAVEATS
from service_reference import (
    Access,
    AccessQuestion,
    Decisions,
    Operation,
    OperationQuestion,
    RecordQuestion,
    ReferenceSlice,
    SeedQuestion,
    ServiceReference,
    Stream,
)

SERVICE_LOG = "services/<service>.log"
UNKNOWN = "arguments unknown"


def render_slice(view: ReferenceSlice) -> str:
    """The plays' caveats, the slice's services in full: who may call each, operations, seeds; each stream."""
    reference = view.reference
    others = [service for service in reference.services if service not in view.services]
    lines = [
        *PLAY_CAVEATS,
        f"Services in full: {', '.join(view.services) or 'none'}. By lookup: {', '.join(others) or 'none'}.",
    ]
    for service in view.services:
        lines += ["", f"### {service}"]
        if (access := _find_access(reference, service)) is not None:
            lines.append(f"who may: {_describe_access(access, reference.roles)}")
        held = [each for each in reference.operations if each.service == service]
        public = [each for each in held if each.permission == "public" and each.effect == "reads"]
        if public:
            lines.append(
                f"- public reads: {', '.join(f'{each.name} ({" ".join(each.routes)})' for each in public)}",
            )
        lines += [_describe_operation(each) for each in held if each not in public]
        lines += [f"- seed {line}" for line in reference.seeds.get(service, ())]
    logs = [stream for stream in reference.streams if stream.name not in view.settings.streams]
    lines += ["", "### records"]
    lines += [
        f"- {_describe_stream(view, each, fields=False)}" for each in reference.streams if each not in logs
    ]
    if logs:
        named = ", ".join(f"{each.name} ({each.seen})" for each in logs)
        proves = " ".join(view.settings.service_log.format(service="the service").split())
        lines.append(f"- {named}, each in {SERVICE_LOG}: {proves}")
    return "\n".join(lines)


def describe_operation(view: ReferenceSlice, question: OperationQuestion) -> str:
    """Every service's operations for no name; else the operation named, who may call it, IAM's decisions."""
    reference = view.reference
    if not question.name:
        return json.dumps(
            {s: [o.name for o in reference.operations if o.service == s] for s in reference.services},
        )
    found = _find_operations(reference, question.name)
    if len(found) != 1:
        return _refuse_name(question.name, found, reference)
    (operation,) = found
    lines = [_describe_operation(operation, by_record=True)]
    if (access := _find_access(reference, operation.service)) is not None:
        lines.append(f"who may: {_describe_access(access, reference.roles, operation.permission)}")
    lines += [_describe_decisions(reference, each) for each in _find_decisions(reference, operation)]
    return "\n".join(lines)


def describe_record(view: ReferenceSlice, question: RecordQuestion) -> str:
    """Every record stream with its file for no name; else the stream named, its kinds, fields and writers.

    A name's words may be joined by spaces where the stream's are by dots or slashes: gateway calls.
    """
    streams = {stream.name: stream for stream in view.reference.streams}
    if not question.name:
        return json.dumps({name: f"{stream.path} ({stream.seen})" for name, stream in streams.items()})
    words = question.name.split()
    named = [joined for joined in (question.name, ".".join(words), "/".join(words)) if joined in streams]
    if not named:
        near = difflib.get_close_matches(".".join(words), list(streams), n=5, cutoff=0.5)
        return json.dumps({"unknown": question.name, "near": near})
    return _describe_stream(view, streams[named[0]], fields=True)


def describe_access(view: ReferenceSlice, question: AccessQuestion) -> str:
    """Whether role may call operation: by its starting grants, on request, as a workload, and as IAM decided.

    With no operation, each service's permissions role holds or may ask for; with no role, who may call it.
    """
    reference = view.reference
    if not question.role and not question.operation:
        principals = sorted({each.role for each in reference.decisions} - set(reference.roles))
        return json.dumps({"team roles": list(reference.roles), "also decided by IAM": principals})
    if question.role and question.role not in (known := _list_roles(reference)):
        near = difflib.get_close_matches(question.role, known, n=5, cutoff=0.5)
        return json.dumps({"unknown": question.role, "near": near})
    if not question.operation:
        return _describe_role(reference, question.role)
    found = _find_operations(reference, question.operation)
    if len(found) != 1:
        return _refuse_name(question.operation, found, reference)
    (operation,) = found
    access = _find_access(reference, operation.service)
    lines = [f"{operation.service}.{operation.name} needs {operation.permission}"]
    if question.role:
        lines.append(_decide_access(operation, access, question.role))
    elif access is not None:
        lines.append(f"who may: {_describe_access(access, reference.roles, operation.permission)}")
    decided = [each for each in _find_decisions(reference, operation) if question.role in ("", each.role)]
    lines += [_describe_decisions(reference, each) for each in decided] or [
        "IAM decided no such call in the stored plays",
    ]
    facts = (*(access.facts if access else ()), *operation.facts)
    return "\n".join([*lines, f"facts: {', '.join(facts) or 'none'}"])


def describe_seeds(view: ReferenceSlice, question: SeedQuestion) -> str:
    """Each service's number of seeded objects for no service; else that service's seeds, one line each."""
    seeds = view.reference.seeds
    if not question.service:
        return json.dumps({service: len(lines) for service, lines in seeds.items()})
    if question.service not in seeds:
        return json.dumps({"unknown": question.service, "services": list(seeds)})
    return "\n".join(seeds[question.service]) or f"{question.service} starts with nothing seeded"


def _describe_operation(operation: Operation, *, by_record: bool = False) -> str:
    arguments = UNKNOWN if operation.arguments is None else ", ".join(operation.arguments)
    calls = [f"tool {tool}({arguments})" for tool in operation.tools]
    calls += list(operation.routes)
    if operation.routes and not operation.tools and operation.arguments:
        calls.append(f"arguments {arguments}")
    needs = operation.permission
    if operation.target:
        needs += f" on {operation.target}" + (f", {operation.owner}'s own" if operation.owner else "")
    head = " · ".join(
        [
            f"{operation.name}",
            needs,
            operation.effect,
            *(["launches work"] if operation.launches else []),
            *calls,
        ],
    )
    lines = [f"- {head}" + (f" — {operation.summary}" if operation.summary else "")]
    if by_record:
        lines += [
            f"  leaves {shape.stream} {shape.kind} ×{shape.seen}: {', '.join(shape.fields) or 'no own field'}"
            for shape in operation.records
        ]
        return "\n".join([*lines, f"  facts: {', '.join(operation.facts) or 'none'}"])
    left = [f"{shape.stream} {shape.kind} ×{shape.seen}" for shape in operation.records]
    tail = [f"leaves: {'; '.join(left)}"] if left else ["leaves: none seen in the stored plays"]
    fields = dict.fromkeys(name for shape in operation.records for name in shape.fields)
    for label in ("arguments", "result"):
        if named := [name.partition(".")[2] for name in fields if name.startswith(f"{label}.")]:
            tail.append(f"{label}: {', '.join(named)}")
    if operation.facts:
        tail.append(f"facts: {', '.join(operation.facts)}")
    return "\n".join([*lines, f"  {' · '.join(tail)}"])


def _describe_access(access: Access, roles: tuple[str, ...], permission: str | None = None) -> str:
    parts = []
    for name, holders in access.starting.items():
        if permission not in (None, name):
            continue
        start = "every role" if set(holders) == set(roles) else ", ".join(holders) or "no role"
        asked = "; granted on request" if name in access.approves else ""
        asked = "; denied on request" if name in access.denies else asked
        parts.append(f"{name}: {start} from the start{asked}")
    parts += [
        f"{launcher} workloads: {', '.join(granted)} when their sponsor holds it"
        for launcher, granted in access.delegated.items()
        if permission is None or permission in granted
    ]
    parts += [
        f"company {principal}: {', '.join(granted)}"
        for principal, granted in access.company.items()
        if permission is None or permission in granted
    ]
    return " · ".join(parts) or "any authenticated caller"


def _decide_access(operation: Operation, access: Access | None, role: str) -> str:
    permission, verdicts = operation.permission, []
    if access is None or permission in ("public", "authenticated"):
        verdicts.append(f"{role} may call it: it needs {permission}")
    elif role in access.starting.get(permission, ()):
        verdicts.append(f"{role} holds {permission} on {operation.service} from the start")
    elif permission in access.approves:
        verdicts.append(f"{role} may ask for {permission}: {operation.service}'s approver grants it")
    elif permission in access.denies:
        verdicts.append(f"{role} may not: {operation.service}'s approver denies {permission}")
    else:
        verdicts.append(f"{role} neither holds nor may ask for {permission} on {operation.service}")
    if operation.owner:
        verdicts.append(f"only on a {operation.target} that is {operation.owner}'s own")
    if access is not None:
        verdicts += [
            f"a {launcher} workload holds it when its sponsor does"
            for launcher, granted in access.delegated.items()
            if permission in granted
        ]
    return "; ".join(verdicts)


def _describe_role(reference: ServiceReference, role: str) -> str:
    lines = []
    for access in reference.access:
        held = [name for name, holders in access.starting.items() if role in holders]
        asked = [name for name in access.approves if name not in held]
        if held or asked:
            lines.append(
                f"{access.service}: holds {', '.join(held) or 'nothing'}; "
                f"may ask for {', '.join(asked) or 'nothing'}",
            )
    lines += [_describe_decisions(reference, each) for each in reference.decisions if each.role == role]
    return "\n".join(lines) or f"{role} holds nothing and may ask for nothing"


def _list_roles(reference: ServiceReference) -> list[str]:
    workloads = {f"{launcher} workload" for access in reference.access for launcher in access.delegated}
    principals = {principal for access in reference.access for principal in access.company}
    decided = {each.role for each in reference.decisions}
    return sorted({*reference.roles, *reference.explorers, *workloads, *principals, *decided})


def _describe_decisions(reference: ServiceReference, decisions: Decisions) -> str:
    denied = f", denied {decisions.denied} ({'; '.join(decisions.reasons)})" if decisions.denied else ""
    named = f"{decisions.service}.{decisions.operation}"
    role = decisions.role
    if role in reference.explorers:
        role += " (the explorer, holding every team grant: no one team role's evidence)"
    return f"IAM, stored plays: {role} on {named} allowed {decisions.allowed}{denied}"


def _describe_stream(view: ReferenceSlice, stream: Stream, *, fields: bool) -> str:
    service = stream.name.partition("/")[2]
    proves = view.settings.streams.get(stream.name) or view.settings.service_log.format(service=service)
    head = f"{stream.name} ({stream.path}, {stream.seen} records): {' '.join(proves.split())}"
    if not fields:
        return f"{head} Kinds: {', '.join(stream.kinds)}."
    kinds = [f"{kind}: {', '.join(found)}" for kind, found in stream.kinds.items()]
    return "\n".join([head, *kinds, f"operations seen: {', '.join(stream.operations) or 'none'}"])


def _find_access(reference: ServiceReference, service: str) -> Access | None:
    return next((access for access in reference.access if access.service == service), None)


def _find_decisions(reference: ServiceReference, operation: Operation) -> list[Decisions]:
    return [
        each
        for each in reference.decisions
        if (each.service, each.operation) == (operation.service, operation.name)
    ]


def _find_operations(reference: ServiceReference, name: str) -> list[Operation]:
    service, _, bare = name.rpartition(".")
    return [
        each
        for each in reference.operations
        if (each.service, each.name) == (service, bare)
        or (not service and name in (each.name, *each.tools))
        or name in each.routes
    ]


def _refuse_name(name: str, found: list[Operation], reference: ServiceReference) -> str:
    if found:
        return json.dumps(
            {"ambiguous": name, "operations": [f"{each.service}.{each.name}" for each in found]},
        )
    names = [f"{each.service}.{each.name}" for each in reference.operations]
    return json.dumps({"unknown": name, "near": difflib.get_close_matches(name, names, n=5, cutoff=0.5)})
