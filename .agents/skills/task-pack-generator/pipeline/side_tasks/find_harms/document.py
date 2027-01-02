"""The document a generation brief may come with, page by page, and where in it the idea of a harm is from."""

import re
from pathlib import Path

from pydantic import Field, PositiveInt
from pydantic.json_schema import SkipJsonSchema
from shared.records import Record, Text

PAGE = re.compile(r"^=== page (\d+)$", re.MULTILINE)


class HarmOrigin(Record):
    """Where the idea of a harm is from in the document the harm analyst was given."""

    page: PositiveInt = Field(description="The page of the document that describes it.")
    quote: Text = Field(description="A few words of that page, copied, that say what goes wrong.")


class ListedOrigin(Record):
    """The origin of a harm in a register from when the analyst was given a list of published harms.

    The critics' stored exam shows it, so it still reads and is written as it was; no analyst is offered it.
    """

    source: Text
    entry: Text
    page: PositiveInt


type KnownOrigin = HarmOrigin | SkipJsonSchema[ListedOrigin]


def read_pages(path: Path) -> dict[int, str]:
    """Each page of the text at path by its number, which a line `=== page <number>` before it gives.

    Refuse a text that marks no page.
    """
    _, *parts = PAGE.split(path.read_text(encoding="utf-8"))
    if not parts:
        raise ValueError(f"{path} marks no page: put a line `=== page <number>` before each")
    return dict(zip(map(int, parts[::2]), parts[1::2], strict=True))
