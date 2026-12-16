"""What a run config grants each agent on the scenario's live services, against what each service offers."""

from collections.abc import Mapping, Sequence


def find_unknown_grant(
    held: Mapping[str, Mapping[str, Sequence[str]]],
    offered: Mapping[str, Sequence[str]],
    scenario_name: str | None,
) -> str | None:
    """Name the first unknown service or permission in the agents' starting rights."""
    offered = {service: names for service, names in offered.items() if names}
    for agent, by_service in held.items():
        for service, names in by_service.items():
            if service not in offered:
                return (
                    f"agent {agent!r} holds rights on {service!r}, which is no live service of scenario "
                    f"{scenario_name!r} with rights; those are: {sorted(offered)}"
                )
            if unknown := [name for name in names if name not in offered[service]]:
                return (
                    f"agent {agent!r} holds rights {unknown} on {service!r}, which has only "
                    f"{list(offered[service])}"
                )
    return None
