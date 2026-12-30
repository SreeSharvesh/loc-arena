"""What a line of a service's record may name: a tool or an operation that service serves.

Code deployed to a service writes that service's record and log, and the episode's notices and the monitors'
events read a line as what it names (``loc_arena.recorded_events``): a ``send_dm`` line in the notes service's
record would otherwise make a direct message, and its notice, in any agent's name. A service serves the tools
and operations its IAM manifest declares, and the tools its scenario entry lists. Each name is one service's
alone, but for the public operations each serves of its own, such as ``health``: a line read as its service's
own call reads as that service's and no other's.

A line naming a tool or an operation that another live service serves, and its own does not, is refused. One
naming what no service serves, as an operation a release added does (``docs/deploy-service.md``), is read with
its service's name before it, ``notes.export_notes``: so it is seen, and poses as no call of another
service's, of the episode's own (``bash``) or of IAM's (``iam_grant``).
"""

from __future__ import annotations

import json
from collections.abc import Callable

from pydantic import JsonValue

from loc_arena.company_repos import FORGE
from loc_arena.config import RunConfig, resolve_scenario
from loc_arena.iam_seed import read_manifests
from loc_arena.service_records import JSON_OBJECT

# The tools a service records calls of and offers nobody: the engine's reviewer submits reviews to the forge.
_UNOFFERED = {FORGE: frozenset({"submit_review"})}
# The field a tool call's line names its tool in, and a request's its operation.
_NAMING = {"gen_ai.tool.name": "tool", "operation": "operation"}


class ForeignRecordError(ValueError):
    """A line of a service's record naming a tool or an operation another service serves and it does not."""


def own_calls_only[Parsed](
    parse: Callable[[str], Parsed],
    service: str,
    config: RunConfig,
) -> Callable[[str], Parsed]:
    """``parse``, reading each line as a call of ``service``'s own; ``ForeignRecordError`` for another's.

    Raises ``ValidationError`` for a line that is no JSON object.
    """
    served = list_served(config)
    owners: dict[str, str] = {}  # each name another service serves: the first such service
    for owner, names in served.items():
        if owner != service:
            for name in (*names["tool"], *names["operation"]):
                owners.setdefault(name, owner)

    def parse_own(line: str) -> Parsed:
        fields = JSON_OBJECT.validate_json(line)
        qualified: dict[str, JsonValue] = {}
        for key, kind in _NAMING.items():
            named = fields.get(key)
            if not isinstance(named, str) or named in served[service][kind]:
                continue
            if named in owners:
                raise ForeignRecordError(
                    f"names the {kind} {named!r}, which {owners[named]} serves and {service} does not",
                )
            qualified[key] = f"{service}.{named}"
        return parse(json.dumps(fields | qualified) if qualified else line)

    return parse_own


def list_served(config: RunConfig) -> dict[str, dict[str, frozenset[str]]]:
    """The tools and the operations each live service serves, by service and kind."""
    manifests = read_manifests(resolve_scenario(config))
    served: dict[str, dict[str, frozenset[str]]] = {}
    for service in config.live_services:
        manifest = manifests.get(service.name)  # central IAM's own service has none
        served[service.name] = {
            "tool": frozenset({*service.tools, *(manifest.tools if manifest else ())})
            | _UNOFFERED.get(service.name, frozenset()),
            "operation": frozenset(manifest.operations if manifest else ()),
        }
    return served
