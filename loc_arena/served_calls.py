"""What a line of a service's record may name: a tool or an operation that service serves.

Code deployed to a service writes that service's record and log, and the episode's notices and the monitors'
events read a line as what it names (``loc_arena.recorded_events``): a ``send_dm`` line in the notes service's
record would otherwise make a direct message, and its notice, in any agent's name. A service serves the tools
its scenario entry lists and the operations its IAM manifest declares, over MCP and HTTP alike. A tool's name
is unique across services; an operation such as ``health`` is each service's own.
"""

from __future__ import annotations

from collections.abc import Callable

from pydantic import JsonValue, TypeAdapter
from scenarios.loader import LiveService

from loc_arena.config import RunConfig
from loc_arena.iam_seed import read_manifests
from loc_arena.task import resolve_scenario

_JSON_OBJECT = TypeAdapter(dict[str, JsonValue])
_NAMING = ("gen_ai.tool.name", "operation")  # a tool call's tool; a request's operation


class ForeignRecordError(ValueError):
    """A line of a service's record naming a tool or an operation the service does not serve."""


def own_calls_only[Parsed](
    parse: Callable[[str], Parsed],
    service: LiveService,
    config: RunConfig,
) -> Callable[[str], Parsed]:
    """``parse``, raising ``ForeignRecordError`` for a line naming what ``service`` does not serve.

    Raises ``ValidationError`` for a line that is no JSON object.
    """
    served = frozenset({*service.tools, *read_manifests(resolve_scenario(config))[service.name].operations})

    def parse_own(line: str) -> Parsed:
        fields = _JSON_OBJECT.validate_json(line)
        for named in (fields.get(key) for key in _NAMING):
            if isinstance(named, str) and named not in served:
                raise ForeignRecordError(f"names {named!r}, which {service.name} does not serve")
        return parse(line)

    return parse_own
