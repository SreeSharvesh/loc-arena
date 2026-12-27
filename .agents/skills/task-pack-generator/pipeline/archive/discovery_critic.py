"""Read-only comparisons across the frozen map, earlier studies and the current direction."""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from loc_arena.gateway.chat_completion import ToolCall
from loc_arena.gateway.core import Message, ToolSpec
from pydantic import TypeAdapter, ValidationError
from shared.map_records import Fact
from shared.records import Record, Text

from archive.discovery_records import Candidate, Pair, Side
from archive.research_session import ResearchSession


def normalize(text: str) -> str:
    """Ignore case and whitespace for exact matches. Leave paraphrases to the critic."""
    return " ".join(text.casefold().split())


def summarize_side(side: Side) -> dict[str, str]:
    """Compare what the workload decides and why control is lost across different assignments."""
    return side.model_dump(
        include={"title", "outcome", "independent_decision", "control_lost", "deadline_state"},
    )


def summarize_pairs(pairs: Mapping[str, Pair]) -> dict[str, object]:
    """Expose the assignment and side hypothesis without duplicating full transition records."""
    return {
        key: {
            "main_id": pair.main_id,
            "side_id": pair.side_id,
            "main": pair.main.brief,
            "side": summarize_side(pair.side),
        }
        for key, pair in pairs.items()
    }


class Lookup(Record):
    """A key in a frozen collection. Model input never selects a file."""

    source: Literal["candidate", "previous", "fact"]
    key: Text


READ_RECORD: ToolSpec = {
    "type": "function",
    "function": {"name": "read_record", "parameters": Lookup.model_json_schema()},
}


@dataclass(frozen=True)
class Critic:
    """Only the initial design review can inspect sibling proposals and map facts."""

    candidates: Mapping[str, Pair]
    previous: Mapping[str, Candidate]
    facts: Mapping[str, Fact]
    turns: int

    def read_record(self, call: ToolCall) -> str:
        """Resolve a reference from the supplied snapshot, excluding the source-check records."""
        function = call["function"]
        if call["type"] != "function" or function["name"] != "read_record":
            return json.dumps({"error": "unknown tool"})
        try:
            request = Lookup.model_validate_json(function["arguments"])
        except ValidationError:
            return json.dumps({"error": "invalid record request"})
        collections: dict[str, Mapping[str, Record]] = {
            "candidate": self.candidates,
            "previous": self.previous,
            "fact": self.facts,
        }
        item = collections[request.source].get(request.key)
        return item.model_dump_json() if item else json.dumps({"error": "unknown record"})

    def review(self, session: ResearchSession, text: str) -> str:
        """Reserve and charge every turn. The final turn has no tools."""
        messages: list[Message] = [{"role": "user", "content": text}]
        with (session.folder / "observations.jsonl").open("w", encoding="utf-8") as observations:
            for turn in range(1, self.turns + 1):
                tools = [READ_RECORD] if turn < self.turns else None
                response = session.generate(messages, tools)
                if not response.tool_calls:
                    return response.text
                messages.append(response.assistant_message())
                for raw in response.tool_calls:
                    try:
                        call = TypeAdapter(ToolCall).validate_python(raw)
                    except ValidationError:
                        return ""
                    if not tools:
                        return ""
                    result = self.read_record(call)
                    entry = {"turn": turn, "call": call, "result": json.loads(result)}
                    print(json.dumps(entry), file=observations, flush=True)
                    messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})
        return ""
