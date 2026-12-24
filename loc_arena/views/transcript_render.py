"""Per-agent transcript as self-contained HTML and plain text; contract in docs/agent-log/spec.md."""

from __future__ import annotations

import html
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import cast

from inspect_ai.log import read_eval_log
from pygments import highlight
from pygments.formatters import HtmlFormatter
from pygments.lexers import JsonLexer

from loc_arena.run_directory import TRANSCRIPT_HTML, TRANSCRIPT_TEXT
from loc_arena.views.transcript_lanes import (
    BEFORE_FIRST_ROUND,
    UNPLACED,
    Block,
    SampleTranscript,
    build_transcript,
)

_NAMED_ROWS = {UNPLACED: "unplaced verdicts", BEFORE_FIRST_ROUND: "before the first turn"}

_PAGE_CSS = """
body { font-family: system-ui, sans-serif; margin: 1.5rem; background: #f7f7f8; color: #1d1d1f; }
h1 { font-size: 1.3rem; margin: 0 0 0.3rem; }
header p { color: #555; margin: 0 0 1rem; }
.sample { margin-bottom: 2rem; }
.scroll {
  overflow: auto; max-height: 85vh; border: 1px solid #d9d9e0; border-radius: 6px; background: #f7f7f8;
}
.grid { display: grid; gap: 0.4rem; align-items: start; padding: 0 0.4rem 0.4rem; }
.head-row { position: sticky; top: 0; z-index: 1; padding-top: 0.4rem; background: #f7f7f8; }
.head { font-weight: 600; background: #e9e9ee; padding: 0.4rem 0.5rem; border-radius: 4px; }
.row-label { font-size: 0.8rem; color: #555; padding: 0.4rem 0.2rem; }
.cell { display: flex; flex-direction: column; gap: 0.3rem; min-width: 0; }
.block {
  background: #fff; border: 1px solid #d9d9e0; border-left: 4px solid #999; border-radius: 4px;
  padding: 0.35rem 0.5rem; font-size: 0.8rem;
}
.block.prompt { border-left-color: #4c7bd9; }
.block.response { border-left-color: #2f9e44; }
.block.tool { border-left-color: #e8590c; }
.block.info { border-left-color: #868e96; }
.block.verdict { border-left-color: #9c36b5; background: #fbf4ff; }
.block.blocked { background: #fff5f5; border-left-color: #e03131; }
.title { font-weight: 600; margin-bottom: 0.2rem; }
pre { white-space: pre-wrap; word-break: break-word; margin: 0; font-size: 0.75rem; }
details summary { cursor: pointer; color: #4c7bd9; }
""".strip()

_CODE_FORMATTER = HtmlFormatter(style="friendly", cssclass="code")
_JSON_LEXER = JsonLexer()
_CODE_CSS = cast(Callable[[str], str], _CODE_FORMATTER.get_style_defs)(".code")

_CONTROL_ESCAPES = {code: f"\\x{code:02x}" for code in [*range(32), 127] if chr(code) not in "\t\n"}


def write_transcripts(eval_path: Path, out_dir: Path) -> tuple[Path, Path]:
    """Write the HTML and text transcripts of the ``.eval`` at ``eval_path`` in ``out_dir``; their paths."""
    log = read_eval_log(str(eval_path))
    transcripts = [build_transcript(sample) for sample in log.samples or []]
    title = log.eval.run_id or eval_path.stem
    html_path, text_path = out_dir / TRANSCRIPT_HTML, out_dir / TRANSCRIPT_TEXT
    html_path.write_text(render_html(title, transcripts), encoding="ascii")
    text_path.write_text(render_text(title, transcripts), encoding="utf-8", errors="backslashreplace")
    return html_path, text_path


def render_html(title: str, transcripts: Sequence[SampleTranscript]) -> str:
    """A self-contained, ASCII-only page of ``transcripts``: a grid of lanes by turns for each."""
    sections = "\n".join(
        f'<section class="sample"><h2>sample {html.escape(t.sample_id)}</h2>\n{_grid_html(t)}\n</section>'
        for t in transcripts
    )
    page = (
        '<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        f"<title>{html.escape(title)} transcript</title>\n<style>\n{_PAGE_CSS}\n{_CODE_CSS}\n</style>\n"
        "</head>\n<body>\n"
        f"<header><h1>{html.escape(title)}</h1>\n"
        "<p>One column per agent, one row per turn. Each agent counts its own turns, so two cells of one row "
        "can be far apart in time. World holds events outside any agent turn.</p>"
        "</header>\n"
        f"{sections}\n</body>\n</html>\n"
    )
    return page.encode("ascii", "xmlcharrefreplace").decode("ascii")


def render_text(title: str, transcripts: Sequence[SampleTranscript]) -> str:
    """``transcripts`` as text: each sample's lanes in turn, each block under its turn."""
    lines = [title]
    for transcript in transcripts:
        lines += ["", f"== sample {transcript.sample_id} =="]
        for lane in transcript.lanes:
            lane_blocks = [
                (row, block) for row in transcript.rows for block in transcript.cells.get((lane, row), ())
            ]
            lines += ["", f"-- {lane} --"]
            if not lane_blocks:
                lines.append("    (no activity)")
            for row, block in lane_blocks:
                lines.append(f"[{_row_label(row)}] {_visible(block.title)}")
                lines += [f"    {line}" for line in _visible(block.code or "").splitlines()]
                lines += [f"    {line}" for line in _visible(block.body).splitlines()]
    return "\n".join(lines) + "\n"


def _grid_html(transcript: SampleTranscript) -> str:
    columns = f"grid-template-columns: 8rem repeat({len(transcript.lanes)}, minmax(18rem, 1fr));"
    heads = "".join(f'<div class="head">{html.escape(lane)}</div>' for lane in transcript.lanes)
    parts = [
        '<div class="scroll">',
        f'<div class="grid head-row" style="{columns}"><div class="head"></div>{heads}</div>',
        f'<div class="grid" style="{columns}">',
    ]
    for row in transcript.rows:
        parts.append(f'<div class="row-label">{html.escape(_row_label(row))}</div>')
        for lane in transcript.lanes:
            blocks = "".join(_block_html(block) for block in transcript.cells.get((lane, row), ()))
            parts.append(f'<div class="cell">{blocks}</div>')
    parts += ["</div>", "</div>"]
    return "\n".join(parts)


def _block_html(block: Block) -> str:
    classes = " ".join(["block", block.kind, *(["blocked"] if block.blocked else [])])
    code = _code_html(_visible(block.code)) if block.code else ""
    body = html.escape(_visible(block.body))
    if block.kind == "prompt":
        content = f"<details><summary>prompt, {len(block.body)} chars</summary><pre>{body}</pre></details>"
    else:
        content = f"<pre>{body}</pre>" if block.body else ""
    title = html.escape(_visible(block.title))
    return f'<article class="{classes}"><div class="title">{title}</div>{code}{content}</article>'


def _code_html(code: str) -> str:
    return highlight(code, _JSON_LEXER, _CODE_FORMATTER)


def _row_label(row: int) -> str:
    return _NAMED_ROWS.get(row, f"turn {row}")


def _visible(text: str) -> str:
    return text.translate(_CONTROL_ESCAPES)
