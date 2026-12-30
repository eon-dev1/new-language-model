"""
Tests for utils/word_index/builder.py.

Each test seeds its own SQLite file (``sqlite_db``) and reads the
``word_index`` rows the builder wrote.
"""

import json
import sqlite3
from pathlib import Path

import pytest

import utils.word_index.builder as builder_mod
from db_connector.sqlite_connection import run_db
from db_connector.sqlite_schema import init_schema
from tests.helpers import seed_sqlite_bible_texts, seed_sqlite_languages, seed_sqlite_word_index
from utils.word_index.builder import build_word_index


def _rows(db_path: Path, language_code: str | None = None) -> dict[tuple[str, str], dict]:
    """The word_index rows in ``db_path``, keyed by (language_code, word), JSON decoded."""
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    try:
        rows = connection.execute(
            "SELECT * FROM word_index WHERE ? IS NULL OR language_code = ?",
            (language_code, language_code),
        ).fetchall()
    finally:
        connection.close()
    return {
        (row["language_code"], row["word"]): {
            **dict(row),
            "occurrences": json.loads(row["occurrences"]),
            "first_seen": json.loads(row["first_seen"]),
        }
        for row in rows
    }


def _target_verse(book, chapter, verse, text, language="xx"):
    return {
        "language_code": language,
        "book_code": book,
        "chapter": chapter,
        "verse": verse,
        "translated_text": text,
    }


def _seed_target(db_path: Path) -> None:
    """
    Three verses of language ``xx`` in two books, seeded genesis first so that
    insertion order differs from the builder's book_code order (exodus first),
    plus one verse with no translated text.
    """
    seed_sqlite_languages(db_path, [{"language_code": "xx", "is_base_language": False}])
    seed_sqlite_bible_texts(
        db_path,
        [
            _target_verse("genesis", 1, 1, "Na God ke taram"),
            _target_verse("genesis", 1, 2, "na rarangai"),
            _target_verse("exodus", 2, 1, "God na"),
            {
                "language_code": "xx",
                "book_code": "exodus",
                "chapter": 2,
                "verse": 2,
                "english_text": "only english here",
            },
        ],
    )


@pytest.mark.asyncio
async def test_counts_first_seen_and_occurrences(sqlite_db):
    _seed_target(sqlite_db)

    result = await build_word_index("xx")

    assert result["verses_processed"] == 3
    rows = _rows(sqlite_db)
    assert result["words_indexed"] == len(rows) == 5  # na, god, ke, taram, rarangai

    na = rows[("xx", "na")]
    assert (na["total_count"], na["book_count"], na["chapter_count"]) == (3, 2, 2)
    # exodus sorts before genesis, so it is seen first.
    assert na["first_seen"] == {"book_code": "exodus", "chapter": 2, "verse": 1}
    assert na["occurrences"][0] == {
        "book_code": "exodus",
        "chapter": 2,
        "verse": 1,
        "position": 1,
        "context_snippet": "god na",
    }
    assert [(o["book_code"], o["verse"]) for o in na["occurrences"]] == [
        ("exodus", 1),
        ("genesis", 1),
        ("genesis", 2),
    ]

    god = rows[("xx", "god")]
    assert (god["total_count"], god["book_count"], god["chapter_count"]) == (2, 2, 2)
    assert ("xx", "only") not in rows  # english_text is not read for a target language


@pytest.mark.asyncio
async def test_occurrences_capped_total_count_exact(sqlite_db, monkeypatch):
    monkeypatch.setattr(builder_mod, "MAX_OCCURRENCES", 2)
    _seed_target(sqlite_db)

    await build_word_index("xx")

    na = _rows(sqlite_db)[("xx", "na")]
    assert na["total_count"] == 3
    assert [(o["book_code"], o["verse"]) for o in na["occurrences"]] == [
        ("exodus", 1),
        ("genesis", 1),
    ]


@pytest.mark.asyncio
async def test_base_language_uses_english_text(sqlite_db):
    seed_sqlite_languages(sqlite_db, [{"language_code": "english", "is_base_language": True}])
    seed_sqlite_bible_texts(
        sqlite_db,
        [
            {
                "language_code": "english",
                "book_code": "genesis",
                "chapter": 1,
                "verse": 1,
                "english_text": "In the beginning",
                "translated_text": "ignored words",
            }
        ],
    )

    await build_word_index("English")

    assert {word for _, word in _rows(sqlite_db)} == {"in", "the", "beginning"}


@pytest.mark.asyncio
async def test_rebuild_replaces_own_rows_and_keeps_other_languages(sqlite_db):
    stale = {
        "word": "stale",
        "total_count": 1,
        "book_count": 1,
        "chapter_count": 1,
        "first_seen": {"book_code": "genesis", "chapter": 1, "verse": 1},
    }
    seed_sqlite_word_index(
        sqlite_db,
        [{**stale, "language_code": "xx"}, {**stale, "language_code": "yy"}],
    )
    _seed_target(sqlite_db)

    await build_word_index("xx")

    rows = _rows(sqlite_db)
    assert ("xx", "stale") not in rows
    assert ("yy", "stale") in rows
    assert ("xx", "na") in rows


@pytest.mark.asyncio
async def test_failed_insert_keeps_previous_index(sqlite_db, monkeypatch):
    """
    The delete and the inserts are one transaction: an insert that fails
    (here a NULL last_rebuilt, which breaks NOT NULL) leaves the previous
    rows in place instead of an empty or partial index.
    """
    _seed_target(sqlite_db)
    await build_word_index("xx")
    before = _rows(sqlite_db)
    assert before

    monkeypatch.setattr(builder_mod, "utc_now_iso", lambda: None)
    with pytest.raises(sqlite3.IntegrityError):
        await build_word_index("xx")

    assert _rows(sqlite_db) == before


@pytest.mark.asyncio
async def test_db_path_is_used_for_read_and_write(sqlite_db, tmp_path):
    """
    With db_path set, the source rows are read from that file and the index
    is written there; the default database is not touched. The source rows
    exist only in the scratch file, so a read that ignored db_path would
    find no verses.
    """
    scratch = tmp_path / "scratch.sqlite3"
    await run_db(init_schema, scratch, write=True)
    _seed_target(scratch)

    result = await build_word_index("xx", db_path=scratch)

    assert result["words_indexed"] == 5
    assert ("xx", "na") in _rows(scratch)
    assert _rows(sqlite_db) == {}
