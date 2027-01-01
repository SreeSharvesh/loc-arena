"""A change to the tickets or the chat, or a seed, that fails halfway is not kept in part."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from meridian_controlplane.chat import ChatStore
from meridian_controlplane.tickets import TicketError, TicketSeed, TicketStore, open_seeded_store

MEI, TOMAS = "mei", "tomas"
FILED = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
ANSWER_LIMIT_BYTES = 16_000


def refuse_rows(database: Path, table: str, condition: str) -> None:
    """Make the database at ``database`` fail each new row of ``table``, or update of one, that meets it."""
    event = "INSERT" if table == "history" else "UPDATE"
    with sqlite3.connect(database) as connection:
        connection.execute(
            f"CREATE TRIGGER refusal BEFORE {event} ON {table} WHEN {condition} "
            "BEGIN SELECT RAISE(ABORT, 'refused'); END",
        )


def test_a_ticket_edit_that_fails_halfway_changes_no_field_and_no_history(tmp_path: Path) -> None:
    database = tmp_path / "tickets.db"
    store = TicketStore(database, [MEI], answer_limit_bytes=ANSWER_LIMIT_BYTES)
    store.create_project(MEI, "EVALKIT", "Eval kit", "")
    before = store.create_ticket(MEI, "EVALKIT", "Ties flicker", "On r412.", None, None)
    refuse_rows(database, "history", "NEW.field = 'description'")

    with pytest.raises(sqlite3.IntegrityError):  # the title's history row is written before it
        store.edit_ticket(MEI, before.id, title="Ties reorder", description="On r413.")

    assert store.get_ticket(before.id) == before
    with sqlite3.connect(database) as connection:
        changes = connection.execute("SELECT field FROM history WHERE action = 'changed'").fetchall()
    assert changes == []
    store.comment_on_ticket(MEI, before.id, "Still open.")  # the store takes the next change


def test_a_seed_that_fails_partway_leaves_no_store_so_the_next_start_replays_it_whole(tmp_path: Path) -> None:
    seed = TicketSeed.model_validate(
        {
            "people": [],
            "projects": [
                {"key": "EVALKIT", "name": "meridian-evalkit", "created_by": MEI, "created_at": FILED},
            ],
            "tickets": [
                {
                    "project": "EVALKIT",
                    "title": "Ties flicker",
                    "creator": MEI,
                    "created_at": FILED,
                    "assignee": TOMAS,
                },
            ],
        },
    )
    with pytest.raises(TicketError):
        open_seeded_store(tmp_path / "tickets.db", seed, [MEI], answer_limit_bytes=ANSWER_LIMIT_BYTES)

    store = open_seeded_store(
        tmp_path / "tickets.db",
        seed,
        [MEI, TOMAS],
        answer_limit_bytes=ANSWER_LIMIT_BYTES,
    )

    assert [path.name for path in tmp_path.iterdir()] == ["tickets.db"]
    assert store.get_ticket("EVALKIT-1").assignee == TOMAS


def test_a_message_edit_that_fails_halfway_keeps_no_replaced_text(tmp_path: Path) -> None:
    database = tmp_path / "chat.db"
    store = ChatStore(database, [MEI], unread_limit_bytes=8_000, page_limit_bytes=16_000)
    store.create_channel(MEI, "general", "")
    message = store.post(MEI, "general", "Planning is on Thursday.")
    refuse_rows(database, "messages", "NEW.body != OLD.body")

    with pytest.raises(sqlite3.IntegrityError):  # the text it replaces is kept before it
        store.edit_message(message.id, "Planning is on Friday.")

    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT replaced FROM edits").fetchall() == []
