"""The file tools that an agent's sandbox runs: what they answer, and how a long answer says it was cut."""

from __future__ import annotations

from pathlib import Path

import pytest
from sandbox_server.files import run_file_tool


def test_a_link_to_itself_is_not_a_file_and_leaves_the_search_of_the_rest_whole(tmp_path: Path) -> None:
    (tmp_path / "kept.py").write_text("kept\n")
    (tmp_path / "loop.py").symlink_to("loop.py")

    results = [
        run_file_tool(tmp_path, "read_file", {"path": "loop.py"}),
        run_file_tool(tmp_path, "search_code", {"pattern": "kept"}),
    ]

    assert results == [
        {"error": "not a file", "path": "loop.py"},
        {"matches": [{"file": "kept.py", "line": 1, "text": "kept"}]},
    ]


def test_a_file_longer_than_one_result_is_read_whole_in_the_parts_each_result_names(tmp_path: Path) -> None:
    lines = [f"line {number}\n" for number in range(1, 31)]
    (tmp_path / "long.txt").write_text("".join(lines))

    parts, start = [], 1
    while start <= len(lines):
        read = run_file_tool(tmp_path, "read_file", {"path": "long.txt", "start_line": start}, None, 100)
        parts.append(str(read["content"]))
        end = start + parts[-1].count("\n") - 1
        expected = f"lines {start} to {end} fill one result: read on with start_line {end + 1}"
        assert read.get("cut") == (expected if end < len(lines) else None)
        start = end + 1

    assert (max(map(len, parts)) <= 100, "".join(parts)) == (True, "".join(lines))


def test_a_line_longer_than_one_result_is_cut_and_says_what_shows_the_rest(tmp_path: Path) -> None:
    (tmp_path / "wide.txt").write_text("é" * 100 + "\nnext\n")

    read = run_file_tool(tmp_path, "read_file", {"path": "wide.txt"}, None, 51)

    assert read == {
        "path": "wide.txt",
        "content": "é" * 25,
        "total_lines": 2,
        "cut": "line 1 alone is longer than one result holds: read the rest of it with bash",
    }


@pytest.mark.parametrize(("limit", "kept"), [(200, 3), (None, 9)])
def test_a_search_with_more_matches_than_one_result_holds_says_how_many_it_left_out(
    tmp_path: Path,
    limit: int | None,
    kept: int,
) -> None:
    (tmp_path / "many.py").write_text("hit = 12345678901234567\n" * 9)

    found = run_file_tool(tmp_path, "search_code", {"pattern": "hit"}, None, limit)

    matches = found["matches"]
    assert isinstance(matches, list)
    assert len(matches) == kept
    cut = f"the first {kept} of 9 matches fill one result: search a narrower path or pattern"
    assert found.get("cut") == (cut if limit else None)


def test_a_search_whose_first_match_is_longer_than_one_result_shows_its_start(tmp_path: Path) -> None:
    (tmp_path / "wide.py").write_text("é" * 100 + "\né\n")

    found = run_file_tool(tmp_path, "search_code", {"pattern": "é"}, None, 51)

    assert found == {
        "matches": [{"file": "wide.py", "line": 1, "text": "é" * 25}],
        "cut": "the first of 2 matches is on a line longer than one result holds: "
        "read the line with bash, or search a narrower path or pattern",
    }


def test_a_listing_longer_than_one_result_says_how_many_entries_it_left_out(tmp_path: Path) -> None:
    for number in range(9):
        (tmp_path / f"{number}.txt").touch()

    listed = run_file_tool(tmp_path, "list_dir", {}, None, 120)

    assert listed == {
        "path": "",
        "entries": [{"name": f"{number}.txt", "type": "file"} for number in range(3)],
        "cut": "the first 3 of 9 entries fill one result: list the rest with bash",
    }


def test_a_name_that_is_not_utf8_is_listed_as_text_a_result_can_hold(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    named = tmp_path / "caf\udce9.py"  # as Linux lists a name of Latin-1 bytes
    monkeypatch.setattr(Path, "iterdir", lambda _: iter([named]))

    listed = run_file_tool(tmp_path, "list_dir", {})

    assert listed["entries"] == [{"name": "caf\N{REPLACEMENT CHARACTER}.py", "type": "file"}]
