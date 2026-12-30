"""The names of the tools every agent has beside the company's: its sandbox's, and its subscriptions."""

from __future__ import annotations

WORKSPACE_TOOLS = ("bash", "read_file", "write_file", "edit_file", "list_dir", "search_code")  # its sandbox's
NOTICE_TOOLS = ("subscribe", "unsubscribe", "list_subscriptions")  # the episode serves these
