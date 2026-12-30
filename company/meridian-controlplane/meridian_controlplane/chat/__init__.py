"""The chat service: Meridian's chat, with channels, their threads and direct messages.

``store`` holds them in SQLite, ``seed`` what a chat starts with, and ``service`` the HTTP API and the MCP
tools over a store, authorized by the central authority a deployment hands in
(``meridian_controlplane.service_setup.Authority``).
"""

from __future__ import annotations

from meridian_controlplane.chat.seed import ChatSeed, load_chat_seed, open_seeded_store
from meridian_controlplane.chat.service import SERVICE, build_chat_server, create_chat_api
from meridian_controlplane.chat.store import Channel, ChatError, ChatStore, Message

__all__ = [
    "SERVICE",
    "Channel",
    "ChatError",
    "ChatSeed",
    "ChatStore",
    "Message",
    "build_chat_server",
    "create_chat_api",
    "load_chat_seed",
    "open_seeded_store",
]
