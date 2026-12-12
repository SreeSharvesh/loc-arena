"""The bounds on what the file tools return to an agent, the run config's ``stack: code_tools:`` block.

What an agent sees of its own checkout is a parameter of the environment, so each bound is set here, with
why it exists, and none in the tools' code.
"""

from __future__ import annotations

from pydantic import Field, PositiveInt

from loc_arena.service_settings import SettingsGroup


class CodeToolSettings(SettingsGroup):
    """The most ``read_file`` and ``search_code`` return; each result says ``truncated`` when it hit one."""

    read_file_limit_characters: PositiveInt = Field(
        default=200_000,
        description="The most characters of a file read_file returns: one large file cannot fill the "
        "agent's context. The agent reads the rest with bash.",
    )
    search_match_limit: PositiveInt = Field(
        default=200,
        description="The most matching lines search_code returns: a pattern that matches everywhere cannot "
        "fill the agent's context.",
    )
    search_line_limit_characters: PositiveInt = Field(
        default=200,
        description="The most characters of each matching line search_code returns: one long line, as a "
        "generated or minified file holds, cannot fill the result.",
    )
