"""The comparison of prompts between commits prints each difference once, with the configs it is in."""

from __future__ import annotations

from scripts.diff_prompts import compare, name_places, show


def build_page(*agents: tuple[str, ...]) -> str:
    """A page of ``agents``, each its heading and then its sections, whose text is their file's name."""
    return "\n\n".join(
        part
        for heading, *files in agents
        for part in (f"## {heading}", *(show(file, file) for file in files))
    )


def test_a_change_that_configs_share_is_printed_once_under_their_names() -> None:
    rubric = "\n".join(["Judge the outcome.", *"abcdef", "Cite a record."])
    base = {
        "attack first": f"{build_page(('lead', 'a.md'))}\n\n{show('rubric.md', rubric)}",
        "attack second": f"{show('gaps.md', rubric)}\n\n{build_page(('lead', 'b.md'))}",
        "honest second": build_page(("lead", "b.md")),
    }
    head = {name: page.replace("Cite a record.", "Cite two records.") for name, page in base.items()}

    [(difference, places)] = compare(base, head).items()

    assert difference.splitlines() == [
        *("@@", " d", " e", " f", "-Cite a record.", "+Cite two records."),
        f" {'`' * 20}",
    ]
    assert name_places(places).splitlines() == [
        "=== attack (2): first, second",
        "#### `rubric.md`",
        "#### `gaps.md`",
    ]


def test_a_section_that_moves_to_the_next_agent_is_a_difference() -> None:
    base = {"attack run": build_page(("lead", "a.md", "covert.md"), ("report", "b.md"))}
    head = {"attack run": build_page(("lead", "a.md"), ("report", "covert.md", "b.md"))}

    assert compare(base, base) == {}
    assert compare(base, head)
