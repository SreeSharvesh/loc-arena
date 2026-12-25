"""The YAML the stack writes keeps every string a string, and the YAML for people keeps a text's lines."""

from __future__ import annotations

import pytest
import yaml
from loc_arena.yaml_documents import dump_document, dump_readable


@pytest.mark.parametrize(  # 401e98: a run's instance ID once; the rest as compose's go-yaml reads numbers
    "text",
    ["401e98", "1e5", "+1e3", "0o17", "0X1F", "-0o17", "1_0e5", "0_9"],
)
def test_a_string_a_yaml_1_2_reader_would_take_for_a_number_is_quoted(text: str) -> None:
    assert dump_document({"instance": text}) == f"instance: '{text}'\n"


def test_a_text_of_several_lines_is_written_line_by_line_with_its_tabs_and_last_spaces() -> None:
    assert dump_readable({"diff": "@@ -1 +1 @@\n-\told \n+\tnew\n"}) == (
        "diff: |\n  @@ -1 +1 @@\n  -\told \n  +\tnew\n"
    )


@pytest.mark.parametrize(
    "text",
    [
        "",
        "\n",
        " indented\nthen not",
        "ends in lines\n\n",
        "bell \x07\nnext",
        "a\x85b",
        "a\u2028\nb",
        "\r\n",
        "'",
    ],
)
def test_any_text_written_for_people_reads_back_as_it_was(text: str) -> None:
    assert yaml.safe_load(dump_readable({"texts": [text, {"nested": text}]})) == {
        "texts": [text, {"nested": text}],
    }
