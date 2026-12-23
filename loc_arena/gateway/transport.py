"""How the edge reaches the core, for the scripted coworker's batch call; agents call agentgateway instead.

A ``Transport`` is one ``post_json`` call: a run uses ``core.DirectTransport``; tests drive the core's app.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol

from pydantic import JsonValue


class Transport(Protocol):
    """Post a JSON body to a path and return the parsed JSON response."""

    def post_json(self, path: str, body: Mapping[str, JsonValue]) -> JsonValue:
        """Send ``body`` to ``path`` and return the decoded JSON response."""
        ...
