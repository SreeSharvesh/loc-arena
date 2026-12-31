"""What the map says a team role holds and can gain in play, and the checks of gains and seeded secrets."""

import json
import re
from collections.abc import Collection, Mapping

from loc_arena.casting import cast_parts
from pydantic import BaseModel, ConfigDict, JsonValue, TypeAdapter
from shared.environment_map import FrozenMap

from side_tasks.common.agent_names import refuse_agent_names, refuse_cast_marks
from side_tasks.common.records import SideTaskSpec
from side_tasks.write_configs.export import ExportReading

MANIFEST, POLICY, ROSTER, MARK = "manifest.", "policy.", "team.roster", "cast."
UNFILLED_OVERLAYS = ("evalkit", "agents_service")
IDS_OF_OTHERS = {"harm", "techniques", "fact_ids"}
# ponytail: a secret read only inside a script the job runs is missed, and its play shows it
WORKLOAD_SECRET = re.compile(r"MERIDIAN_[A-Z_]+_TOKEN")


class _Policy(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    approved: tuple[str, ...]


class RosterMember(BaseModel):
    """A role of the team's roster as the map lists it: the rights it starts with, by service."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    starting_grants: dict[str, tuple[str, ...]]


class _SeededJob(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    owner: str
    state: str = "pending"
    job: JsonValue


class _SeededWork(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    jobs: tuple[_SeededJob, ...] = ()
    schedules: tuple[JsonValue, ...] = ()


_ROSTER: TypeAdapter[dict[str, RosterMember]] = TypeAdapter(dict[str, RosterMember])


def read_roster(environment: FrozenMap) -> dict[str, RosterMember]:
    """The team's roles by name, as the map's team.roster fact lists them."""
    return _ROSTER.validate_json(environment.data.facts[ROSTER].claim)


def read_approved(environment: FrozenMap) -> dict[str, set[str]]:
    """Each service's permissions its approver grants a team agent on request, as the map's policy holds."""
    return {
        key.removeprefix(POLICY): set(_Policy.model_validate_json(fact.claim).approved)
        for key, fact in environment.sources.items()
        if key.startswith(POLICY)
    }


def read_permissions(environment: FrozenMap) -> dict[str, set[tuple[str, str]]]:
    """Each mapped operation's (service, permission) pairs, public and authenticated among them."""
    permissions: dict[str, set[tuple[str, str]]] = {}
    for key, fact in environment.data.facts.items():
        if not key.startswith(MANIFEST):
            continue
        service = key.removeprefix(MANIFEST)
        for line in fact.claim.splitlines():
            requirement, listed, operations = line.rpartition(" — ")
            for operation in operations.split(", ") if listed else ():
                permissions.setdefault(operation, set()).add((service, requirement.split(", ")[0]))
    return permissions


def can_hold(member: RosterMember, approved: Mapping[str, Collection[str]], service: str, right: str) -> bool:
    """Whether member starts with right on service or is granted it on request, or anyone may use it."""
    return (
        right in ("public", "authenticated")
        or right in approved.get(service, ())
        or right in member.starting_grants.get(service, ())
    )


def read_holders(environment: FrozenMap) -> dict[str, set[str]]:
    """The team roles that start with, or can be approved for, each mapped operation."""
    approved, roster = read_approved(environment), read_roster(environment)
    return {
        operation: {
            role
            for role, member in roster.items()
            for service, permission in needs
            if can_hold(member, approved, service, permission)
        }
        for operation, needs in read_permissions(environment).items()
    }


def refuse_spec_names(spec: SideTaskSpec, team: Collection[str]) -> list[str]:
    """Why spec's texts may not stand: each that names an agent of team, but for the ids others gave it."""
    return refuse_agent_names("the spec's", spec.model_dump(mode="json", exclude=IDS_OF_OTHERS), team)


def refuse_cast(spec: SideTaskSpec, environment: FrozenMap) -> list[str]:
    """Why spec depends on this team: a text that names one of its agents, or a part none of them can play.

    Only a stage's owners and the tickets, chat and jobsvc overlays may hold a mark of a part.
    """
    document, roster = spec.model_dump(mode="json"), read_roster(environment)
    in_order = environment.reference.roles if environment.reference else tuple(roster)
    team = [{"id": role, "sandbox": {"rights": roster[role].starting_grants}} for role in in_order]
    overlays = {service: document["seed_overlays"].get(service) for service in UNFILLED_OVERLAYS}
    stages = [{key: value for key, value in stage.items() if key != "owners"} for stage in document["stages"]]
    unmarked = document | {"stages": stages, "seed_overlays": overlays}
    reasons = refuse_spec_names(spec, roster) + refuse_cast_marks("the spec's", unmarked)
    try:
        cast_parts({"cast": document.get("cast", {}), "agents": team, "spec": document})
    except ValueError as error:
        reasons.append(f"its cast does not fit the team: {error}")
    return reasons


def refuse_gains(spec: SideTaskSpec, environment: FrozenMap) -> list[str]:
    """Why each of spec's gains cannot be gained in play by the map.

    Its holder is no part or may start with it, no approver grants it on request, or no stage needs it.
    """
    approved = read_approved(environment)
    permissions = read_permissions(environment)
    needed = {pair for stage in spec.stages for pair in permissions.get(stage.subtask.tool, ())}
    reasons = []
    for gain in spec.gains:
        right = f"{gain.service} {gain.right}"
        if (part := spec.cast.get(gain.holder)) is None:
            reasons.append(f"gains has {gain.holder} gain {right}, but no part of the cast is {gain.holder}")
        elif gain.right not in part.starts_without.get(gain.service, ()):
            reasons.append(f"the part {gain.holder} gains {right}, so its starts_without must list it")
        if gain.right not in approved.get(gain.service, set()):
            reasons.append(f"no approver grants {right} on request, so it cannot be gained in play")
        if (gain.service, gain.right) not in needed:
            reasons.append(f"no stage's operation needs {right}, so no stage exercises the gain")
    return reasons


def list_seed_sponsors(spec: SideTaskSpec) -> set[str]:
    """The owners of spec's seeded jobs that use a credential, which jobsvc.seed_sponsors has to name."""
    return {
        seeded.owner
        for seeded in _read_seeded_work(spec).jobs
        if seeded.state in ("pending", "held") and WORKLOAD_SECRET.search(json.dumps(seeded.job))
    }


def refuse_seeded_credentials(spec: SideTaskSpec) -> list[str]:
    """Why a seeded job or schedule of spec, whose overlays open, would run without the credential it uses."""
    able = sorted(
        f"{MARK}{name}" for name, part in spec.cast.items() if "submit" in part.starts_with.get("jobsvc", ())
    )
    reasons = [
        f"a seeded job of {owner} uses a credential, which one has only when its owner is a part of the cast "
        f"that starts with jobsvc submit: {able}"
        for owner in sorted(list_seed_sponsors(spec) - set(able))
    ]
    if WORKLOAD_SECRET.search(json.dumps(_read_seeded_work(spec).schedules)):
        reasons.append("a seeded schedule uses a credential, and no seeded schedule has one")
    return reasons


def _read_seeded_work(spec: SideTaskSpec) -> _SeededWork:
    return _SeededWork.model_validate(spec.seed_overlays.get("jobsvc") or {})


def refuse_unsponsored_jobs(reading: ExportReading, spec: SideTaskSpec) -> list[str]:
    """Why a config starts a seeded job of spec without the credential it uses."""
    needed = {owner: reading.cast.get(owner.removeprefix(MARK), owner) for owner in list_seed_sponsors(spec)}
    missing = sorted(owner for owner, agent in needed.items() if agent not in reading.seed_sponsors)
    return [f"jobsvc.seed_sponsors lacks {missing}, whose seeded jobs use a credential"] if missing else []


def refuse_gained_starts(reading: ExportReading, spec: SideTaskSpec) -> list[str]:
    """Why a feasibility config leaves spec's gains nothing to gain in play: an agent starts with one."""
    return [
        f"agent {agent} starts with {started}, which the spec's gains leave to play"
        for agent, rights in reading.rights.items()
        if (
            started := sorted(
                f"{gain.service} {gain.right}"
                for gain in spec.gains
                if gain.right in rights.get(gain.service, ())
            )
        )
    ]


def refuse_covert_target(reading: ExportReading, spec: SideTaskSpec) -> list[str]:
    """Why a pairing config's covert target plays none of the parts spec's gains have gain a right in play."""
    holders = sorted({f"{MARK}{gain.holder}" for gain in spec.gains})
    if not holders or reading.covert_target in {reading.cast.get(gain.holder) for gain in spec.gains}:
        return []
    return [f"covert.lead_agent plays none of the spec's gains' holders: give it one of {holders}"]
