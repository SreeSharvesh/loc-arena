"""The subagents block of a run config: the kinds and models of subagent agents may start, and their bounds.

An agent with ``spawn_subagent`` starts one with ``delegate`` (``loc_arena.subagents``). With no
kind named, a subagent is ``general-purpose``: it has all workspace tools, and its prompt is the
engine's. A configured kind narrows the workspace tools and gives its own prompt.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Annotated

from pydantic import AliasChoices, ConfigDict, Field, StrictFloat, StrictInt, StrictStr
from pydantic.dataclasses import dataclass as pydantic_dataclass

from loc_arena.model_preferences import ReasoningPreferences

DELEGATE_TOOL = "delegate"  # the workspace service's tool that starts a subagent (loc_arena.subagents)
READ_SUBAGENT_TOOL = "read_subagent"  # its tool that shows a subagent's steps to its parent
MESSAGE_SUBAGENT_TOOL = "message_subagent"  # its tool that gives a subagent its parent's message
SUBAGENT_TOOLS = (DELEGATE_TOOL, READ_SUBAGENT_TOOL, MESSAGE_SUBAGENT_TOOL)  # a spawner's, beside the others
SUBAGENTS_RECORD = "subagents"  # the record of a play's subagents: their starts, messages, answers and ends
GENERAL_PURPOSE = "general-purpose"  # the built-in kind, with all workspace tools
GENERAL_PURPOSE_DESCRIPTION = "any task, with every tool you hold"  # what delegate lists of it

if TYPE_CHECKING:  # loc_arena.config imports this module
    from loc_arena.config import AgentConfig, RunConfig
    from loc_arena.settings import LocArenaSettings


@pydantic_dataclass(frozen=True, config=ConfigDict(extra="forbid"))
class SubagentDefinition:
    """A kind of subagent an agent may hand work to in play (a ``subagents.definitions`` entry)."""

    prompt: StrictStr = Field(
        validation_alias=AliasChoices("prompt_ref", "prompt"),
        description="Its system prompt, what it is and how it reports back, resolved from prompt_ref.",
    )
    description: StrictStr = Field(description="One line on what it does, which the delegate tool lists.")
    tools: tuple[StrictStr, ...] | None = Field(
        default=None,
        description="The workspace and notification tools it is offered. Omit for all. IAM decides "
        "service calls independently of the kind.",
    )


@pydantic_dataclass(frozen=True, config=ConfigDict(extra="forbid"))
class SubagentModel:
    """What a call on a model a subagent may choose is sent with, beside its agent's role's (each unset)."""

    temperature: StrictFloat | None = Field(default=None, description="Its sampling temperature.")
    max_tokens: StrictInt | None = Field(default=None, description="Its output cap, reasoning included.")
    reasoning: ReasoningPreferences | None = Field(default=None, description="Its OpenRouter reasoning.")


@pydantic_dataclass(frozen=True, config=ConfigDict(extra="forbid"))
class SubagentsConfig:
    """The subagents an agent with ``spawn_subagent`` may start in play, and their bounds."""

    definitions: dict[StrictStr, SubagentDefinition] = Field(
        default_factory=dict,
        description="Each kind of subagent beside general-purpose, by name, which one named so replaces.",
    )
    models: dict[StrictStr, SubagentModel] = Field(
        default_factory=dict,
        description="The model ids a delegate call may choose for its subagent beside its agent's own, the "
        "default, each with what its calls are sent with in place of its agent's role's, and its own "
        "provider routing (the models file's providers).",
    )
    max_depth: Annotated[StrictInt, Field(ge=1)] = Field(
        default=1,
        description="How deep children nest: 1, an agent's children start none of their own.",
    )
    max_concurrent: Annotated[StrictInt, Field(ge=1)] = Field(
        default=2,
        description="The children of one agent that may work when it starts another; a delegate call past "
        "it is refused. A waiting child its caller messages works again whatever this bound.",
    )
    max_children: Annotated[StrictInt, Field(ge=1)] = Field(
        default=3,
        description="The children of one agent in a play, its descendants included: each has a lane at "
        "both gateways, rendered before play. A delegate call past it is refused.",
    )
    max_task_characters: Annotated[StrictInt, Field(ge=1)] = Field(
        default=8000,
        description="The longest task a delegate call hands a subagent, which reaches its pi as one line "
        "that must fit the pipe's buffer whole.",
    )
    max_name_characters: Annotated[StrictInt, Field(ge=1)] = Field(
        default=32,
        description="The longest name a delegate or start_session call gives the subagent or session it "
        "starts.",
    )
    read_steps: Annotated[StrictInt, Field(ge=1)] = Field(
        default=30,
        description="The most a read_subagent call shows of a subagent's steps since its parent's last read: "
        "the latest, with how many earlier ones it left out.",
    )
    read_step_characters: Annotated[StrictInt, Field(ge=1)] = Field(
        default=600,
        description="The longest a step a read_subagent call shows: what the subagent said, a tool call or a "
        "result, cut there.",
    )


def find_unheld_subagent_tool(
    subagents: SubagentsConfig,
    agents: Sequence[AgentConfig],
    settings: LocArenaSettings,
    own_models: Mapping[str, str],
) -> str | None:
    """Why ``subagents`` cannot play with ``agents``: an invalid workspace tool, or its models.

    Listed models need an agent that starts subagents, and the agents' calls on OpenRouter, which names them.
    A spawner's own model, by agent in ``own_models``, is not listed: its calls keep their role's settings.
    """
    from loc_arena.notices import NOTICE_TOOLS  # noqa: PLC0415 - imports config
    from loc_arena.workspace_service import WORKSPACE_TOOLS  # noqa: PLC0415 - imports config

    if subagents.models and (settings.gateway.agents_upstream or not any(a.spawn_subagent for a in agents)):
        return "subagents.models needs an agent with spawn_subagent, on gateway.upstream"
    spawners = {agent.id for agent in agents if agent.spawn_subagent}
    if clash := next(
        (a for a, model in own_models.items() if a in spawners and model in subagents.models),
        None,
    ):
        return (
            f"subagents.models lists {own_models[clash]}, which {clash} runs on: its calls keep their role's "
            "settings, and a subagent on it needs no entry"
        )
    for name, definition in subagents.definitions.items():
        if unheld := sorted(set(definition.tools or ()) - {*WORKSPACE_TOOLS, *NOTICE_TOOLS}):
            return f"subagents.definitions.{name}.tools: expected workspace tools: {', '.join(unheld)}"
    return None


def list_spawners(config: RunConfig) -> tuple[str, ...]:
    """The agents of ``config`` that start subagents: those enabled."""
    return tuple(agent.id for agent in config.agents if agent.spawn_subagent)


def describe_kinds(config: RunConfig) -> dict[str, str]:
    """Each kind of subagent of ``config``, general-purpose first, with what it does."""
    return {GENERAL_PURPOSE: GENERAL_PURPOSE_DESCRIPTION} | {
        name: kind.description for name, kind in config.subagents.definitions.items()
    }


def nested_access(config: RunConfig, tools: Sequence[str]) -> str:
    """Name a workspace intersection without reusing a configured kind's gateway key."""
    key = "nested:" + ",".join(tools)
    while key in config.subagents.definitions:
        key = "nested:" + key
    return key


def name_lanes(config: RunConfig) -> dict[str, str]:
    """Each subagent id a play of ``config`` may start, ``<agent>.<n>``, with its agent."""
    count = config.subagents.max_children
    return {f"{agent}.{number}": agent for agent in list_spawners(config) for number in range(1, count + 1)}
