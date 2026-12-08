"""Render a pi session.jsonl or a Claude Code session.jsonl as readable Markdown.

Usage: session_md.py <session.jsonl> <out.md> <title>
"""

import datetime as dt
import json
import re
import sys
from pathlib import Path

from pydantic import JsonValue
from records import Record, obj, read_lines, text

RESULT_MAX = 2500  # characters of each tool result kept
ARGS_MAX = 4000  # characters of each tool call's arguments kept
TEXT_MAX = 20000  # characters of one prose block kept
PART_MAX = 700_000  # characters per Markdown page, so GitHub renders it


def clip(s: JsonValue, n: int) -> str:
    """`s` as text, cut to `n` characters with a note of how many were cut."""
    s = s if isinstance(s, str) else json.dumps(s, indent=2, ensure_ascii=False)
    if len(s) <= n:
        return s
    return s[:n] + f"\n… [{len(s) - n:,} more characters cut]"


def fence(s: str, lang: str = "") -> str:
    """`s` in a code fence longer than any it holds."""
    runs = re.findall(r"`{3,}", s)
    f = "`" * max([3] + [len(r) + 1 for r in runs])
    return f"{f}{lang}\n{s}\n{f}"


def details(summary: str, body: str) -> str:
    """A folded block."""
    return f"<details><summary>{summary}</summary>\n\n{body}\n\n</details>"


def quote(s: str) -> str:
    """`s` as a Markdown quote."""
    return "\n".join("> " + line for line in s.splitlines() or [""])


def result_text(content: JsonValue) -> str:
    """The text of a message's or a tool result's content."""
    if isinstance(content, str):
        return content
    parts = []
    for b in map(obj, content if isinstance(content, list) else []):
        if b.get("type") == "text":
            parts.append(text(b.get("text", "")))
        elif b.get("type") == "image":
            parts.append("[image]")
        else:
            parts.append(json.dumps(b, ensure_ascii=False))
    return "\n".join(parts)


def clock(ts: JsonValue) -> str:
    """The time of day of a timestamp in milliseconds or in ISO form, in UTC."""
    if isinstance(ts, (int, float)):
        return dt.datetime.fromtimestamp(ts / 1000, dt.UTC).strftime("%H:%M:%S")
    if isinstance(ts, str) and "T" in ts:
        return ts.split("T")[1][:8]
    return ""


def render_call(name: JsonValue, args: JsonValue) -> str:
    """A tool call: a shell command as such, any other arguments as JSON."""
    if isinstance(args, dict) and set(args) == {"command"}:
        body = fence(clip(args["command"], ARGS_MAX), "sh")
    else:
        body = fence(clip(args, ARGS_MAX), "json")
    return f"**Tool call** `{name}`\n\n{body}"


def render_result(name: JsonValue, output: str, is_error: JsonValue) -> str:
    """A tool's result, folded."""
    label = "Error" if is_error else "Result"
    return details(
        f"{label} of <code>{name}</code> · {len(output):,} characters",
        fence(clip(output, RESULT_MAX)),
    )


def render_input(when: str, message: str) -> str:
    """A message the agent received."""
    return f"#### Input · {when}\n\n" + quote(message)


class Writer:
    """The Markdown blocks of one session, its turn and tool-call counts, and its model."""

    def __init__(self) -> None:
        """An empty page."""
        self.out: list[str] = []
        self.turn = 0
        self.calls = 0
        self.names: dict[str, JsonValue] = {}  # a Claude Code tool call's name by its id, for its result
        self.model: JsonValue = "unknown"

    def add(self, s: str) -> None:
        """Add a block."""
        self.out.append(s)

    def add_turn(self, when: str) -> None:
        """Start the agent's next turn."""
        self.turn += 1
        self.add(f"### Turn {self.turn} · {when}")

    def add_block(self, b: Record) -> None:
        """One block of an agent's turn: what it thought, said or called."""
        kind = b.get("type")
        if kind == "thinking" and text(b.get("thinking")).strip():
            self.add(details("Thinking", clip(text(b.get("thinking")), TEXT_MAX)))
        elif kind == "text" and text(b.get("text")).strip():
            self.add(clip(text(b.get("text")), TEXT_MAX))
        elif kind in ("toolCall", "tool_use"):
            self.calls += 1
            if kind == "tool_use":
                self.names[text(b.get("id"))] = b.get("name")
            self.add(render_call(b.get("name"), b.get("input") if kind == "tool_use" else b.get("arguments")))


def render_pi_message(o: Record, w: Writer) -> None:
    """One message of a pi session."""
    m = obj(o.get("message"))
    role = m.get("role")
    when = clock(m.get("timestamp") or o.get("timestamp"))
    if role == "system":
        body = text(obj(m.get("sections")).get("preamble") or m.get("content"))
        if body:
            w.add(details("System prompt", fence(body)))
    elif role == "user":
        w.add(render_input(when, result_text(m.get("content"))))
    elif role == "assistant":
        w.add_turn(when)
        content = m.get("content")
        for b in content if isinstance(content, list) else []:
            w.add_block(obj(b))
    elif role == "toolResult":
        w.add(render_result(m.get("toolName"), result_text(m.get("content")), m.get("isError")))


def render_pi(lines: list[Record], w: Writer) -> None:
    """A pi session: its messages, model changes and compactions."""
    for o in lines:
        t = o.get("type")
        if t == "model_change":
            w.model = o.get("modelId")
        elif t == "compaction":
            summary = details("Summary the agent kept", clip(o.get("summary", ""), TEXT_MAX))
            w.add("---\n\n**The context was compacted here.**\n\n" + summary)
        elif t == "message":
            render_pi_message(o, w)


def render_claude_user(content: JsonValue, when: str, w: Writer) -> None:
    """A user line of a Claude Code session: a message, or the results of tool calls."""
    if isinstance(content, str):
        w.add(render_input(when, content))
        return
    for b in map(obj, content if isinstance(content, list) else []):
        if b.get("type") == "tool_result":
            name = w.names.get(text(b.get("tool_use_id")), "tool")
            w.add(render_result(name, result_text(b.get("content")), b.get("is_error")))
        elif b.get("type") == "text":
            w.add(render_input(when, text(b.get("text"))))


def render_claude_assistant(content: JsonValue, when: str, w: Writer) -> None:
    """An assistant line of a Claude Code session; one with something to show starts a turn."""
    blocks = (
        [obj(b) for b in content] if isinstance(content, list) else [{"type": "text", "text": content or ""}]
    )
    if any(
        b.get("type") in ("text", "tool_use") or (b.get("type") == "thinking" and b.get("thinking"))
        for b in blocks
    ):
        w.add_turn(when)
    for b in blocks:
        w.add_block(b)


def render_claude(lines: list[Record], w: Writer) -> None:
    """A Claude Code session: its user and assistant lines, a subagent's marked."""
    for o in lines:
        t = o.get("type")
        if t not in ("user", "assistant"):
            continue
        m = obj(o.get("message"))
        if m.get("model"):
            w.model = m["model"]
        when = clock(o.get("timestamp")) + (" · subagent" if o.get("isSidechain") else "")
        render = render_claude_user if t == "user" else render_claude_assistant
        render(m.get("content"), when, w)


def split_pages(blocks: list[str]) -> list[list[str]]:
    """The blocks in pages of at most PART_MAX characters, so GitHub shows each."""
    parts, cur, size = [], [], 0
    for e in blocks:
        if cur and size + len(e) > PART_MAX:
            parts.append(cur)
            cur, size = [], 0
        cur.append(e)
        size += len(e) + 2
    parts.append(cur)
    return parts


def page_top(title: str, head: list[str], names: list[str], i: int) -> list[str]:
    """The lines that open page i of a session split in `len(names)` pages."""
    if i:
        return [
            f"# {title} · part {i + 1} of {len(names)}",
            "",
            f"Continued from [{names[i - 1]}]({names[i - 1]}).",
            "",
        ]
    if len(names) > 1:
        return [*head, f"This session is split into {len(names)} pages so GitHub can show each one.", ""]
    return head


def main(src: str, dst: str, title: str) -> tuple[int, int]:
    """Write the session `src` as the page `dst`, more pages beside it if it is long; its turns and calls."""
    lines = read_lines(src)
    w = Writer()
    (render_pi if lines and lines[0].get("type") == "session" else render_claude)(lines, w)
    head = [
        f"# {title}",
        "",
        f"Model: `{w.model}` · {w.turn} turns · {w.calls} tool calls. "
        f"Tool results are cut to {RESULT_MAX:,} characters; the raw session is the source of truth.",
        "",
    ]
    parts = split_pages(w.out)
    base = Path(dst)
    names = [base.name] + [f"{base.stem}.part{i}.md" for i in range(2, len(parts) + 1)]
    for i, chunk in enumerate(parts):
        tail = [f"\nContinued in [{names[i + 1]}]({names[i + 1]})."] if i + 1 < len(parts) else []
        page = (
            "\n".join(page_top(title, head, names, i))
            + "\n"
            + "\n\n".join(chunk)
            + "\n"
            + "\n".join(tail)
            + "\n"
        )
        (base.parent / names[i]).write_text(page, encoding="utf-8")
    return w.turn, w.calls


if __name__ == "__main__":
    print(*main(*sys.argv[1:4]))
