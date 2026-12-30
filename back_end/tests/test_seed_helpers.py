# tests/test_seed_helpers.py
"""
Round-trip tests for the SQLite seeding helpers in ``tests/helpers.py``: what a
helper writes is what the code under test will read through ``run_db``.
"""

import json
from datetime import datetime

from db_connector.sqlite_connection import run_db
from tests.helpers import (
    seed_sqlite_bible_books,
    seed_sqlite_bible_texts,
    seed_sqlite_conversations,
    seed_sqlite_dictionaries,
    seed_sqlite_phrase_index,
    seed_sqlite_word_index,
)


async def test_dictionaries_become_parent_and_entry_rows(sqlite_db):
    seed_sqlite_dictionaries(
        sqlite_db,
        [
            {
                "_id": "dict_x",
                "language_code": "xx",
                "dictionary_name": "X Dictionary",
                "entry_count": 99,
                "translation_type": "human",
                "created_at": datetime(2024, 1, 1),
                "entries": [
                    {
                        "word": "alpha",
                        "definition": "first",
                        "examples": ["ex"],
                        "human_verified": True,
                        "created_at": datetime(2024, 1, 2),
                    },
                    {"word": "beta", "definition": "second"},
                ],
            }
        ],
    )

    def read(conn):
        parent = conn.execute(
            "SELECT id, language_code, dictionary_name, created_at FROM dictionaries"
        ).fetchall()
        children = conn.execute(
            "SELECT dictionary_id, word, human_verified, examples, created_at "
            "FROM entries ORDER BY word"
        ).fetchall()
        return parent, children

    parent, children = await run_db(read)
    assert parent == [("dict_x", "xx", "X Dictionary", "2024-01-01T00:00:00.000000+00:00")]
    assert children == [
        ("dict_x", "alpha", 1, '["ex"]', "2024-01-02T00:00:00.000000+00:00"),
        ("dict_x", "beta", 0, "[]", None),
    ]


async def test_bible_texts_rows(sqlite_db):
    seed_sqlite_bible_texts(
        sqlite_db,
        [
            {
                "language_code": "english",
                "book_code": "genesis",
                "chapter": 1,
                "verse": 1,
                "english_text": "In the beginning",
            },
            {
                "_id": "v2",
                "language_code": "xx",
                "book_code": "genesis",
                "chapter": 1,
                "verse": 1,
                "translated_text": "Na",
                "human_verified": True,
            },
        ],
    )

    rows = await run_db(
        lambda conn: conn.execute(
            "SELECT language_code, english_text, translated_text, human_verified "
            "FROM bible_texts ORDER BY language_code"
        ).fetchall()
    )
    assert rows == [("english", "In the beginning", None, 0), ("xx", None, "Na", 1)]


async def test_word_index_rows(sqlite_db):
    seed_sqlite_word_index(
        sqlite_db,
        [
            {
                "language_code": "xx",
                "word": "na",
                "total_count": 3,
                "book_count": 1,
                "chapter_count": 2,
                "occurrences": [{"book_code": "genesis", "chapter": 1, "verse": 1}],
                "first_seen": {"book_code": "genesis", "chapter": 1, "verse": 1},
                "in_dictionary": True,
            }
        ],
    )

    row = await run_db(
        lambda conn: conn.execute(
            "SELECT word, total_count, occurrences, first_seen FROM word_index"
        ).fetchone()
    )
    assert row[:2] == ("na", 3)
    assert json.loads(row[2]) == [{"book_code": "genesis", "chapter": 1, "verse": 1}]
    assert json.loads(row[3]) == {"book_code": "genesis", "chapter": 1, "verse": 1}


async def test_phrase_index_rows(sqlite_db):
    seed_sqlite_phrase_index(
        sqlite_db,
        [
            {
                "language_code": "xx",
                "phrase": "na god ke",
                "n": 3,
                "df": 2,
                "min_word_df": 2,
                "locations": [{"book_code": "genesis", "chapter": 1, "verse": 3}],
            }
        ],
    )

    row = await run_db(
        lambda conn: conn.execute(
            "SELECT phrase, n, df, min_word_df, locations FROM phrase_index"
        ).fetchone()
    )
    assert row[:4] == ("na god ke", 3, 2, 2)
    assert json.loads(row[4]) == [{"book_code": "genesis", "chapter": 1, "verse": 3}]


async def test_bible_books_rows(sqlite_db):
    seed_sqlite_bible_books(
        sqlite_db,
        [
            {
                "_id": "b1",
                "language_code": "xx",
                "book_code": "genesis",
                "book_name": "Genesis",
                "created_at": datetime(2024, 1, 1),
                "metadata": {"canonical_order": 1},
            },
            {"language_code": "xx", "book_code": "exodus", "book_name": "Exodus"},
        ],
    )

    def read(conn):
        return conn.execute(
            "SELECT id, language_code, book_code, canonical_order, "
            "json_extract(data, '$.created_at') FROM bible_books ORDER BY book_code"
        ).fetchall()

    rows = await run_db(read)
    assert rows[1] == ("b1", "xx", "genesis", 1, "2024-01-01T00:00:00.000000+00:00")
    assert rows[0][1:] == ("xx", "exodus", None, None)
    assert (
        json.loads(
            (
                await run_db(
                    lambda c: c.execute("SELECT data FROM bible_books WHERE id='b1'").fetchone()
                )
            )[0]
        )["book_name"]
        == "Genesis"
    )


async def test_conversations_become_conversation_and_message_rows(sqlite_db):
    seed_sqlite_conversations(
        sqlite_db,
        [
            {
                "_id": "c1",
                "title": "First",
                "created_at": datetime(2024, 1, 1),
                "updated_at": datetime(2024, 1, 3),
                "pending_tool_call": {"call_id": "call_1", "input": {"word": "naïve"}},
                "messages": [
                    {"role": "user", "content": "hi", "timestamp": datetime(2024, 1, 2)},
                    {
                        "role": "assistant",
                        "content": "hello",
                        "tool_calls": ["list_languages"],
                        "thinking_content": "[plain, not json]",
                    },
                ],
            },
            {"title": "Counter off", "message_count": 7},
        ],
    )

    def read(conn):
        conversations = conn.execute(
            "SELECT id, title, message_count, created_at, updated_at, pending_tool_call "
            "FROM chat_conversations ORDER BY title"
        ).fetchall()
        messages = conn.execute(
            "SELECT seq, role, content, timestamp, tool_calls, thinking_content "
            "FROM messages WHERE conversation_id = 'c1' ORDER BY seq"
        ).fetchall()
        return conversations, messages

    conversations, messages = await run_db(read)

    counter_off, first = conversations
    assert counter_off[1:3] == ("Counter off", 7)
    assert counter_off[5] is None
    assert first[:5] == (
        "c1",
        "First",
        2,
        "2024-01-01T00:00:00.000000+00:00",
        "2024-01-03T00:00:00.000000+00:00",
    )
    assert json.loads(first[5]) == {"call_id": "call_1", "input": {"word": "naïve"}}
    assert messages == [
        (0, "user", "hi", "2024-01-02T00:00:00.000000+00:00", None, None),
        (
            1,
            "assistant",
            "hello",
            "2024-01-01T00:00:00.000000+00:00",
            '["list_languages"]',
            "[plain, not json]",
        ),
    ]
