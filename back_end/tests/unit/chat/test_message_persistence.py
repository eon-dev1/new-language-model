"""
Tests for the chat persistence helpers in shared/llm_tool_loop.py.

Both helpers catch every exception and log a warning, so a wrong statement shows
up as a conversation that does not remember, never as an error. These tests read
the stored rows back instead of checking that nothing was raised.
"""

import asyncio
import json
import logging
import sqlite3

import pytest

from shared.llm_tool_loop import _append_message, _save_pending_tool_call
from tests.helpers import seed_sqlite_conversations

OLD_TIMESTAMP = "2024-01-01T00:00:00.000000+00:00"
OBJECT_ID_STYLE = "65f0a1b2c3d4e5f6a7b8c9d0"
TOOL_CALL = {"id": "call_1", "name": "update_grammar_category", "input": {"word": "naïve"}}


def _rows(db_path, sql: str, parameters=()) -> list[tuple]:
    connection = sqlite3.connect(db_path)
    try:
        return connection.execute(sql, parameters).fetchall()
    finally:
        connection.close()


def _messages(db_path, conversation_id: str) -> list[tuple]:
    return _rows(
        db_path,
        "SELECT seq, role, content, tool_calls, thinking_content FROM messages "
        "WHERE conversation_id = ? ORDER BY seq",
        (conversation_id,),
    )


def _conversation(db_path, conversation_id: str) -> tuple:
    return _rows(
        db_path,
        "SELECT message_count, updated_at, pending_tool_call FROM chat_conversations WHERE id = ?",
        (conversation_id,),
    )[0]


@pytest.fixture
def conversation(sqlite_db) -> str:
    seed_sqlite_conversations(sqlite_db, [{"_id": "conv", "title": "T"}])
    return "conv"


class TestAppendMessage:
    async def test_numbers_messages_from_zero_and_keeps_the_count(self, sqlite_db, conversation):
        await _append_message(conversation, "user", "first")
        await _append_message(conversation, "assistant", "second")

        assert [
            (seq, role, content) for seq, role, content, _, _ in _messages(sqlite_db, conversation)
        ] == [
            (0, "user", "first"),
            (1, "assistant", "second"),
        ]
        assert _conversation(sqlite_db, conversation)[0] == 2

    async def test_updated_at_advances(self, sqlite_db, conversation):
        await _append_message(conversation, "user", "hello")

        updated_at = _conversation(sqlite_db, conversation)[1]
        assert updated_at > OLD_TIMESTAMP
        assert len(updated_at) == 32  # fixed-width stored form

    async def test_count_is_recounted_not_incremented(self, sqlite_db):
        seed_sqlite_conversations(
            sqlite_db,
            [
                {
                    "_id": "off",
                    "message_count": 9,
                    "messages": [{"role": "user", "content": "a"}],
                }
            ],
        )

        await _append_message("off", "assistant", "b")

        assert _conversation(sqlite_db, "off")[0] == 2

    async def test_tool_calls_round_trip_and_are_null_when_absent_or_empty(
        self, sqlite_db, conversation
    ):
        await _append_message(conversation, "assistant", "with", tool_calls=["a", "b"])
        await _append_message(conversation, "assistant", "none")
        await _append_message(conversation, "assistant", "empty", tool_calls=[])

        stored = [tool_calls for _, _, _, tool_calls, _ in _messages(sqlite_db, conversation)]
        assert json.loads(stored[0]) == ["a", "b"]
        assert stored[1:] == [None, None]

    async def test_thinking_content_is_stored_as_given(self, sqlite_db, conversation):
        await _append_message(conversation, "assistant", "x", thinking_content='["not", "json"]')
        await _append_message(conversation, "assistant", "y", thinking_content="")
        await _append_message(conversation, "assistant", "z")

        stored = [thinking for _, _, _, _, thinking in _messages(sqlite_db, conversation)]
        assert stored == ['["not", "json"]', None, None]

    async def test_object_id_style_id_works(self, sqlite_db):
        seed_sqlite_conversations(sqlite_db, [{"_id": OBJECT_ID_STYLE}])

        await _append_message(OBJECT_ID_STYLE, "user", "hi")

        assert len(_messages(sqlite_db, OBJECT_ID_STYLE)) == 1

    async def test_unknown_conversation_writes_nothing_and_logs(self, sqlite_db, caplog):
        with caplog.at_level(logging.WARNING, logger="shared.llm_tool_loop"):
            await _append_message("missing", "user", "hi")

        assert _rows(sqlite_db, "SELECT COUNT(*) FROM messages") == [(0,)]
        assert "Failed to persist message" in caplog.text
        assert "'missing'" in caplog.text

    async def test_insert_and_count_update_are_one_transaction(self, sqlite_db, conversation):
        connection = sqlite3.connect(sqlite_db)
        try:
            connection.execute(
                "CREATE TRIGGER refuse_update BEFORE UPDATE ON chat_conversations "
                "BEGIN SELECT RAISE(ABORT, 'refused'); END"
            )
            connection.commit()
        finally:
            connection.close()

        await _append_message(conversation, "user", "hi")  # the failure is swallowed

        assert _messages(sqlite_db, conversation) == []

    async def test_concurrent_appends_get_distinct_consecutive_seqs(self, sqlite_db, conversation):
        await asyncio.gather(*(_append_message(conversation, "user", f"m{n}") for n in range(30)))

        assert [seq for seq, *_ in _messages(sqlite_db, conversation)] == list(range(30))
        assert _conversation(sqlite_db, conversation)[0] == 30


class TestSavePendingToolCall:
    async def test_stores_the_documented_blob(self, sqlite_db, conversation):
        messages = [{"role": "user", "content": "go"}]

        await _save_pending_tool_call(
            conversation, messages, TOOL_CALL, "the system prompt", thinking_enabled=True
        )

        pending = json.loads(_conversation(sqlite_db, conversation)[2])
        assert set(pending) == {
            "call_id",
            "tool_name",
            "input",
            "messages_snapshot",
            "thinking_enabled",
            "created_at",
            "system_prompt",
        }
        assert pending["call_id"] == "call_1"
        assert pending["tool_name"] == "update_grammar_category"
        assert pending["input"] == {"word": "naïve"}
        assert pending["messages_snapshot"] == messages
        assert pending["thinking_enabled"] is True
        assert pending["system_prompt"] == "the system prompt"
        assert len(pending["created_at"]) == 32

    async def test_system_prompt_is_absent_when_not_given(self, sqlite_db, conversation):
        await _save_pending_tool_call(conversation, [], TOOL_CALL)

        pending = json.loads(_conversation(sqlite_db, conversation)[2])
        assert "system_prompt" not in pending
        assert pending["thinking_enabled"] is False

    async def test_updated_at_advances(self, sqlite_db, conversation):
        await _save_pending_tool_call(conversation, [], TOOL_CALL)

        assert _conversation(sqlite_db, conversation)[1] > OLD_TIMESTAMP

    async def test_unknown_conversation_is_silent(self, sqlite_db):
        await _save_pending_tool_call("missing", [], TOOL_CALL)

        assert _rows(sqlite_db, "SELECT COUNT(*) FROM chat_conversations") == [(0,)]
