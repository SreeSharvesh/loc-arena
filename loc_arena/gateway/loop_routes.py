"""The inference gateway's routes for the agents' loops, one per agent for its model calls, and for the host.

An agent's loop calls ``/loop/<agent id>/<the chat path>``, and each subagent it starts
``/loop/<subagent id>/<the chat path>`` on the same route. Each loop has a token of its own, which names it in
the call record and works on its own address alone. A route takes as many calls as its loops make: the play's
dollar ceiling, which the episode keeps (``loc_arena.play_spend``), bounds them. A loop given a number of
calls, the run reader's, is refused past it (429). Each call goes upstream with the request fields its config
sets for that agent's model. The host calls ``/host/<the chat path>``, where an answer may take longer.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from pydantic import JsonValue, SecretStr

from loc_arena.json_types import JsonInput

LOOP_ROUTE_PREFIX = "loop"
HOST_ROUTE_PREFIX = "host"
GRACE_SECONDS = 5
AGENTS_KEY_SECRET_NAME = "agents_upstream_key"  # the key of gateway.agents_upstream, when a run sets one
NEVER_REFILLS = "87600h"  # a rate-limit bucket that refills once in ten years counts calls per play
_REQUESTED_MODEL = "json(request.body).model"  # the model a call names, read before the gateway parses it
_OWN_ADDRESS = f'request.path.startsWith("/{LOOP_ROUTE_PREFIX}/" + apiKey.caller + "/")'


def derive_loop_token(episode_token: str, loop: str) -> str:
    """``loop``'s own token, keyed by the episode's: the host and the episode program each derive it."""
    return hmac.new(episode_token.encode(), f"loop:{loop}".encode(), hashlib.sha256).hexdigest()


@dataclass(frozen=True)
class Loops:
    """The agents' loops that call the gateway themselves.

    ``calls`` holds each loop and how many calls it may make in a play, none for as many as it makes; every
    one goes upstream with that loop's ``overrides``, the request fields the run config sets for its model:
    sampling, routing, reasoning.
    """

    calls: Mapping[str, int | None]
    overrides: Mapping[str, Mapping[str, JsonValue]]  # by agent, as calls is
    # One caller for every route, and its token; none: each loop has its own token, for its own address.
    caller: tuple[str, SecretStr] | None = None
    allow: str = "size(request.body) >= 0"  # the rule a call passes: any body, read so the record keeps it
    children: Mapping[str, Sequence[str]] = field(default_factory=dict)  # by agent: its subagents' paths
    # By agent whose subagents may choose a model: each model it admits, with that model's request fields.
    models: Mapping[str, Mapping[str, Mapping[str, JsonValue]]] = field(default_factory=dict)

    def list_tokens(self, episode_token: str) -> dict[str, str]:
        """The token of each caller the loops' routes admit."""
        if self.caller is not None:
            name, token = self.caller
            return {name: token.get_secret_value()}
        lanes = [lane for agent in self.calls for lane in (agent, *self.children.get(agent, ()))]
        return {lane: derive_loop_token(episode_token, lane) for lane in lanes}


def bound_wait(seconds: float) -> dict[str, dict[str, JsonInput]]:
    """The policy that bounds the wait for a response's headers, and each wait for more of its body."""
    return {"timeout": {"requestTimeout": f"{seconds}s", "responseIdleTimeout": f"{seconds}s"}}


def render_host_route(
    policies: Mapping[str, Mapping[str, JsonInput]],
    backends: Sequence[JsonInput],
    chat_path: str,
    seconds: float,
) -> JsonInput:
    """The host's route: ``policies``, which admit its token alone, and a longer wait than its ``seconds``.

    If the route gave up first, its 504 would count as an outage and the call would be sent, and paid, twice.
    """
    return {
        "name": HOST_ROUTE_PREFIX,
        "matches": [{"path": {"exact": f"/{HOST_ROUTE_PREFIX}/{chat_path}"}}],
        "policies": {
            **policies,
            **bound_wait(seconds + GRACE_SECONDS),
            "authorization": {"rules": [{"allow": "size(request.body) >= 0"}]},
            "urlRewrite": {"path": {"full": f"/{chat_path}"}},
        },
        "backends": list(backends),
    }


def render_loop_routes(
    loops: Loops | None,
    policies: Mapping[str, Mapping[str, JsonInput]],
    backends: Sequence[JsonInput],
    chat_path: str,
    upstream_chat_path: str,
) -> list[JsonInput]:
    """Each loop's route (agentgateway v1.6 schema): ``policies``, which admit the loops' tokens, and its own.

    A loop calls on ``chat_path``; its calls reach ``backends`` on ``upstream_chat_path``.
    """
    if loops is None:
        return []
    return [
        {
            "name": f"{LOOP_ROUTE_PREFIX}-{agent}",
            "matches": [
                {"path": {"exact": f"/{LOOP_ROUTE_PREFIX}/{lane}/{chat_path}"}}
                for lane in (agent, *loops.children.get(agent, ()))
            ],
            "policies": {
                **policies,
                **_render_request_fields(loops, agent),
                "urlRewrite": {"path": {"full": f"/{upstream_chat_path}"}},
                **(
                    {}
                    if calls is None
                    else {
                        "localRateLimit": [
                            {
                                "type": "requests",
                                "maxTokens": calls,
                                "tokensPerFill": 1,
                                "fillInterval": NEVER_REFILLS,
                            },
                        ],
                    }
                ),
            },
            "backends": list(backends),
        }
        for agent, calls in loops.calls.items()
    ]


def _render_request_fields(loops: Loops, agent: str) -> dict[str, JsonInput]:
    """How ``agent``'s route sets each call's request fields, and which calls it admits.

    Parsed as a chat completion, a call gets its agent's overrides. A route whose subagents may choose a model
    sets each field from the model the call names, drops one that model has none of, and admits only those
    models.
    """
    own: list[JsonInput] = [{"require": _OWN_ADDRESS}] if loops.caller is None else []
    if agent not in loops.models:
        ai = {"routes": {"*": "completions"}, "overrides": dict(loops.overrides[agent])}
        return {"ai": ai, "authorization": {"rules": [*own, {"allow": loops.allow}]}}
    models, named = loops.models[agent], _REQUESTED_MODEL
    fields = dict.fromkeys(field for settings in models.values() for field in settings)
    transformations = {
        field: f"{json.dumps({m: s[field] for m, s in models.items() if field in s})}[{named}]"
        for field in fields
    }
    allow = f"{named} in {json.dumps(list(models))} && !has(json(request.body).models)"  # no fallback list
    return {
        "ai": {"routes": {"*": "completions"}, "transformations": transformations},
        "authorization": {"rules": [*own, {"allow": allow}]},
    }
