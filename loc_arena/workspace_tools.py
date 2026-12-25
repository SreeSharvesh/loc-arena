"""The names of the tools the workspace service serves every agent."""

from __future__ import annotations

WORKSPACE_TOOLS = ("bash", "read_file", "write_file", "edit_file", "list_dir", "search_code")
NOTICE_TOOLS = ("subscribe", "unsubscribe", "list_subscriptions")  # what a session is told of
