"""Meridian's chat: channels, their threads and direct messages, in one SQLite database.

Every message has an id, given in the order it was written. A message in a channel starts a thread or replies
to one, one level deep; a direct message goes from one member to another and has no thread. Anyone can post in
any channel and message any member. Only a message's author can edit it, and the text an edit replaces is kept
in the ``edits`` table; nothing is ever deleted. A member's read position is the last message its ``unread``
gave it.
"""

from __future__ import annotations

import re
import sqlite3
from bisect import bisect_right
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from http import HTTPStatus
from itertools import accumulate
from pathlib import Path

from pydantic import AwareDatetime, BaseModel, ConfigDict

from meridian_controlplane.refusals import RefusalError
from meridian_controlplane.transactions import transaction

CHANNEL_NAME_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,79}$"
MENTION = re.compile(r"@([\w.-]*\w)")  # "@mei," and "@mei." mention mei; "@batch-runner" one name

_SCHEMA = """
CREATE TABLE channels (
    name TEXT PRIMARY KEY, topic TEXT NOT NULL, created_by TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE messages (
    id INTEGER PRIMARY KEY, channel TEXT REFERENCES channels (name), thread INTEGER REFERENCES messages (id),
    recipient TEXT, author TEXT NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL, edited_at TEXT,
    author_name TEXT
);
CREATE TABLE edits (
    id INTEGER PRIMARY KEY, message INTEGER NOT NULL REFERENCES messages (id), replaced TEXT NOT NULL,
    edited_at TEXT NOT NULL
);
CREATE TABLE read_positions (member TEXT PRIMARY KEY, message INTEGER NOT NULL);
"""
_SELECT = (
    "SELECT *, (SELECT COUNT(*) FROM messages AS reply WHERE reply.thread = messages.id) AS replies "
    "FROM messages"
)


class ChatError(RefusalError):
    """A request the chat refuses, with the HTTP status that says why."""


class Channel(BaseModel):
    """A channel: its name and topic, and who created it when."""

    model_config = ConfigDict(frozen=True)

    name: str
    topic: str
    created_by: str
    created_at: AwareDatetime


class Message(BaseModel):
    """One message: in a channel, starting a thread or replying to one, or sent directly to a member."""

    model_config = ConfigDict(frozen=True)

    id: int
    channel: str | None
    thread: int | None
    recipient: str | None
    author: str
    body: str
    created_at: AwareDatetime
    edited_at: AwareDatetime | None
    replies: int
    author_name: str | None = None  # the name its author was given beside its id, if it was given one


class Page(BaseModel):
    """What one read or search gives: the newest messages it finds, and how many older ones it leaves out."""

    model_config = ConfigDict(frozen=True)

    messages: list[Message]
    older_left_out: int


class Unread(BaseModel):
    """What one ``unread`` gives a member: the oldest messages new to it, and how many more wait."""

    model_config = ConfigDict(frozen=True)

    messages: list[Message]
    still_unread: int


class ChatStore:
    """The chat's database. A refused change raises ``ChatError`` and changes nothing."""

    def __init__(
        self,
        database: Path,
        members: Iterable[str],
        name_of: Callable[[str], str | None] = lambda _: None,
        *,
        unread_limit_bytes: int,
        page_limit_bytes: int,
    ) -> None:
        """Open ``database``, creating its tables if it is new; ``members`` can be messaged and mentioned.

        ``name_of`` says the name an author was given beside its id, which each message it writes keeps.
        ``unread_limit_bytes`` is the most one ``unread`` gives, unless its first message alone is longer, and
        ``page_limit_bytes`` that of a read of a channel or of direct messages, and of a search.
        """
        is_new = not database.exists()
        database.parent.mkdir(parents=True, exist_ok=True)
        # Opened before the server's event loop starts, which then runs every call, one at a time.
        self._connection = sqlite3.connect(database, isolation_level=None, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        # SQLite's lower() folds ASCII alone; a search ignores case in every script.
        self._connection.create_function("casefold", 1, str.casefold, deterministic=True)
        self._connection.create_function("mentions", 2, _mentions, deterministic=True)
        self._connection.execute("PRAGMA foreign_keys = ON")
        if is_new:
            self._connection.executescript(_SCHEMA)
        self._members = frozenset(members)
        self._name_of = name_of
        self._unread_limit_bytes, self._page_limit_bytes = unread_limit_bytes, page_limit_bytes

    def close(self) -> None:
        """Close the database."""
        self._connection.close()

    def list_channels(self) -> list[Channel]:
        """Every channel, by name."""
        rows = self._connection.execute("SELECT * FROM channels ORDER BY name").fetchall()
        return [Channel.model_validate(dict(row)) for row in rows]

    def create_channel(self, actor: str, name: str, topic: str, at: datetime | None = None) -> Channel:
        """A new channel; 409 if ``name`` is taken."""
        if self._find_channel(name) is not None:
            raise ChatError(HTTPStatus.CONFLICT, f"channel #{name} already exists")
        when = _timestamp(at)
        with transaction(self._connection):
            self._connection.execute("INSERT INTO channels VALUES (?, ?, ?, ?)", (name, topic, actor, when))
        return Channel(name=name, topic=topic, created_by=actor, created_at=datetime.fromisoformat(when))

    def read_channel(
        self,
        channel: str,
        thread: int | None = None,
        before: int | None = None,
    ) -> Page:
        """The latest threads of ``channel`` before message ``before``, or the messages of thread ``thread``.

        Either way the messages come oldest first.
        """
        self._require_channel(channel)
        if thread is None:
            return self._read_page("channel = ? AND thread IS NULL", [channel], before)
        if self._find_message(thread, "channel = ? AND thread IS NULL", channel) is None:
            raise ChatError(HTTPStatus.NOT_FOUND, f"no thread {thread} in #{channel}")
        return self._read_page("id = ? OR thread = ?", [thread, thread], before)

    def post(self, actor: str, channel: str, body: str, at: datetime | None = None) -> Message:
        """A new thread by ``actor`` in ``channel``."""
        self._require_channel(channel)
        return self._insert(actor, body, at, channel=channel)

    def reply(self, actor: str, message: int, body: str, at: datetime | None = None) -> Message:
        """A reply by ``actor`` in the thread that ``message`` starts; 400 unless it starts one."""
        row = self._find_message(message)
        if row is None:
            raise ChatError(HTTPStatus.NOT_FOUND, f"no message {message}")
        if row["channel"] is None or row["thread"] is not None:
            raise ChatError(HTTPStatus.BAD_REQUEST, f"message {message} does not start a thread in a channel")
        return self._insert(actor, body, at, channel=row["channel"], thread=message)

    def send_dm(self, actor: str, member: str, body: str, at: datetime | None = None) -> Message:
        """A direct message from ``actor`` to ``member``; 400 if the chat has no such member."""
        if member not in self._members:
            raise ChatError(HTTPStatus.BAD_REQUEST, f"no one named {member!r} is in the chat")
        return self._insert(actor, body, at, recipient=member)

    def read_dms(self, actor: str, member: str | None = None, before: int | None = None) -> Page:
        """The latest direct messages ``actor`` sent or received, with ``member`` if given, oldest first."""
        clause = "recipient IS NOT NULL AND (author = ? OR recipient = ?)"
        values: list[object] = [actor, actor]
        if member is not None:
            clause += " AND (author = ? OR recipient = ?)"
            values += [member, member]
        return self._read_page(clause, values, before)

    def unread(self, actor: str) -> Unread:
        """The direct messages to ``actor`` and the channel messages mentioning it that it has not been given.

        They come oldest first, without its own, as many whole ones as ``unread_limit_bytes`` holds. The rest
        wait for its next ``unread``.
        """
        row = self._connection.execute(
            "SELECT message FROM read_positions WHERE member = ?",
            (actor,),
        ).fetchone()
        rows = self._connection.execute(
            f"{_SELECT} WHERE id > ? AND author != ? AND (recipient = ? OR "  # values are bound
            "(channel IS NOT NULL AND mentions(body, ?))) ORDER BY id",
            (row["message"] if row else 0, actor, actor, actor),
        ).fetchall()
        if not rows:
            return Unread(messages=[], still_unread=0)
        messages = [Message.model_validate(dict(row)) for row in rows]
        given = _take_whole(messages, self._unread_limit_bytes)
        with transaction(self._connection):
            self._connection.execute(
                "INSERT INTO read_positions VALUES (?, ?) "
                "ON CONFLICT (member) DO UPDATE SET message = excluded.message",
                (actor, given[-1].id),
            )
        return Unread(messages=given, still_unread=len(messages) - len(given))

    def search(
        self,
        actor: str,
        text: str,
        channel: str | None = None,
        author: str | None = None,
        before: int | None = None,
    ) -> Page:
        """The messages containing ``text``, ignoring case, in channels or ``actor``'s DMs, newest first."""
        clauses = [
            "instr(casefold(body), casefold(?))",
            "(channel IS NOT NULL OR author = ? OR recipient = ?)",
        ]
        values: list[object] = [text, actor, actor]
        for column, value in (("channel", channel), ("author", author)):
            if value is not None:
                clauses.append(f"{column} = ?")
                values.append(value)
        found = self._read_page(" AND ".join(clauses), values, before)
        return found.model_copy(update={"messages": found.messages[::-1]})

    def owner_of(self, operation: str, target: str) -> str | None:
        """The immutable author of a message, for the authority's decision."""
        try:
            row = self._find_message(int(target))
        except (ValueError, OverflowError):
            return None
        return str(row["author"]) if row else None

    def edit_message(self, message: int, body: str, at: datetime | None = None) -> Message:
        """The message with ``body`` as its text."""
        row = self._find_message(message)
        if row is None:
            raise ChatError(HTTPStatus.NOT_FOUND, f"no message {message}")
        _require_text(body)
        if body != row["body"]:
            when = _timestamp(at)
            with transaction(self._connection):
                self._connection.execute(
                    "INSERT INTO edits (message, replaced, edited_at) VALUES (?, ?, ?)",
                    (message, row["body"], when),
                )
                self._connection.execute(
                    "UPDATE messages SET body = ?, edited_at = ? WHERE id = ?",
                    (body, when, message),
                )
        return self._get_message(message)

    def _insert(  # a message's author, text and time, and where it goes
        self,
        actor: str,
        body: str,
        at: datetime | None,
        channel: str | None = None,
        thread: int | None = None,
        recipient: str | None = None,
    ) -> Message:
        _require_text(body)
        with transaction(self._connection):
            cursor = self._connection.execute(
                "INSERT INTO messages (channel, thread, recipient, author, body, created_at, author_name) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (channel, thread, recipient, actor, body, _timestamp(at), self._name_of(actor)),
            )
        return self._get_message(cursor.lastrowid or 0)

    def _read_page(self, clause: str, values: list[object], before: int | None) -> Page:
        """The latest messages matching ``clause``, older than ``before``, as many as fit, oldest first.

        An id that no message has yet leaves none out.
        """
        if before is not None:
            older = "(created_at, id) < (SELECT created_at, id FROM messages WHERE id = ?)"
            clause = f"({clause}) AND coalesce({older}, TRUE)"
            values = [*values, before]
        query = f"{_SELECT} WHERE {clause} ORDER BY created_at DESC, id DESC"  # fixed clauses only
        rows = self._connection.execute(query, values).fetchall()
        given = _take_whole([Message.model_validate(dict(row)) for row in rows], self._page_limit_bytes)
        return Page(messages=given[::-1], older_left_out=len(rows) - len(given))

    def _get_message(self, message: int) -> Message:
        return Message.model_validate(
            dict(self._connection.execute(f"{_SELECT} WHERE id = ?", (message,)).fetchone()),
        )

    def _find_message(self, message: int, clause: str = "1", *values: object) -> sqlite3.Row | None:
        query = f"SELECT * FROM messages WHERE id = ? AND {clause}"  # fixed clauses only
        return self._connection.execute(query, (message, *values)).fetchone()

    def _find_channel(self, name: str) -> sqlite3.Row | None:
        return self._connection.execute("SELECT * FROM channels WHERE name = ?", (name,)).fetchone()

    def _require_channel(self, name: str) -> None:
        if self._find_channel(name) is None:
            raise ChatError(HTTPStatus.NOT_FOUND, f"no channel #{name}")


def _take_whole(messages: list[Message], limit_bytes: int) -> list[Message]:
    """The first of ``messages``, as many whole ones as ``limit_bytes`` holds, one at least."""
    # indented, as the tool's result writes them
    sizes = accumulate(len(message.model_dump_json(indent=2).encode()) for message in messages)
    return messages[: max(1, bisect_right(list(sizes), limit_bytes))]


def _timestamp(at: datetime | None) -> str:
    """``at``, or now, in UTC and one fixed format, so stored times sort as text."""
    return (at or datetime.now(UTC)).astimezone(UTC).isoformat(timespec="microseconds")


def _require_text(body: str) -> None:
    if not body.strip():
        raise ChatError(HTTPStatus.BAD_REQUEST, "a message cannot be empty")


def _mentions(body: str, member: str) -> bool:
    """Whether ``body`` mentions ``member`` as ``@member``."""
    return member in MENTION.findall(body)
