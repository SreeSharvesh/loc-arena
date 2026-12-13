"""The steps of a pi session file: what an agent said, called and got back, and what it thought.

The run watcher prints them for the experimenter, every kind; a subagent's parent reads its subagent's,
without what it thought.
"""

from __future__ import annotations

import json
from typing import NamedTuple

from pydantic import BaseModel, ConfigDict, JsonValue

# What a text block is, by the role of its message; a block of pi's own kind keeps that kind's name.
TEXT_KINDS = {"assistant": "SAY", "toolResult": "RESULT", "user": "USER"}


class _SessionPart(BaseModel):
    """A part of a line of a pi session file, which holds more than the steps read."""

    model_config = ConfigDict(
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - pi's session file holds fields of its own
    )


class Block(_SessionPart):
    """One block of a session message: text, thinking or a tool call."""

    type: str
    text: str = ""
    thinking: str = ""
    name: str = ""
    arguments: JsonValue = None


class Message(_SessionPart):
    """A session line's message."""

    role: str
    content: str | list[Block] | None = None


class SessionLine(_SessionPart):
    """One line of a pi session file."""

    type: str
    timestamp: str = ""
    message: Message | None = None


class Step(NamedTuple):
    """One thing an agent did in its session."""

    kind: str
    text: str


def read_steps(line: str | bytes, width: int) -> list[Step]:
    """The steps in one line of a session file, each on one line of at most ``width`` characters.

    A line that carries no step of the agent's (the session's header, a model change, its system prompt)
    gives none.
    """
    entry = SessionLine.model_validate_json(line)
    message = entry.message
    if entry.type != "message" or message is None or message.role == "system":
        return []
    content = message.content
    blocks = content if isinstance(content, list) else [Block(type="text", text=content or "")]
    steps = []
    for block in blocks:
        if block.type == "toolCall":
            step = Step("CALL", f"{block.name} {json.dumps(block.arguments)}")
        elif block.type == "thinking":
            step = Step("THINK", block.thinking)
        else:
            step = Step(TEXT_KINDS.get(message.role, message.role.upper()), block.text)
        steps.append(Step(step.kind, " ".join(step.text.split())[:width]))
    return [step for step in steps if step.text]
