"""
Tests for sync_bible_books_from_texts.

The emitted bible_books documents have ``chapters == [{chapter, verse_count}, ...]``
sorted by chapter, with no ``chapter_number`` key and no embedded ``verses`` array.
Rows are read back through ``run_db``, the way the readers see them.
"""

import json
from unittest.mock import patch

import pytest

from db_connector.sqlite_connection import run_db
from db_connector.sqlite_schema import init_schema
from tests.helpers import seed_sqlite_bible_books, seed_sqlite_bible_texts
from utils.usfm_parser.usfm_importer import sync_bible_books_from_texts


def _verses(language_code: str, book_code: str, chapter_sizes: dict[int, int]) -> list[dict]:
    return [
        {
            "language_code": language_code,
            "book_code": book_code,
            "chapter": chapter,
            "verse": verse,
            "translated_text": "x",
        }
        for chapter, size in chapter_sizes.items()
        for verse in range(1, size + 1)
    ]


async def _books(language_code: str | None = None, db_path=None) -> dict[str, dict]:
    def read(conn):
        return conn.execute(
            "SELECT id, data FROM bible_books WHERE (? IS NULL OR language_code = ?)",
            (language_code, language_code),
        ).fetchall()

    return {
        json.loads(data)["book_code"]: {"id": row_id, **json.loads(data)}
        for row_id, data in await run_db(read, db_path)
    }


class TestSyncBibleBooksCanonicalShape:
    async def test_chapters_sorted_and_shaped_correctly(self, sqlite_db):
        # Chapter 2 is inserted before chapter 1 on purpose.
        seed_sqlite_bible_texts(sqlite_db, _verses("english", "genesis", {2: 3, 1: 4}))

        count = await sync_bible_books_from_texts("english")

        assert count == 1
        genesis = (await _books())["genesis"]
        assert genesis["chapters"] == [
            {"chapter": 1, "verse_count": 4},
            {"chapter": 2, "verse_count": 3},
        ]
        assert genesis["total_chapters"] == 2
        assert genesis["total_verses"] == 7
        assert genesis["book_name"] == "Genesis"
        assert genesis["translation_status"] == "imported"

    async def test_no_legacy_chapter_number_or_verses(self, sqlite_db):
        seed_sqlite_bible_texts(sqlite_db, _verses("english", "genesis", {1: 2}))

        await sync_bible_books_from_texts("english")

        for chapter in (await _books())["genesis"]["chapters"]:
            assert set(chapter) == {"chapter", "verse_count"}

    async def test_does_not_write_language_name(self, sqlite_db):
        seed_sqlite_bible_texts(sqlite_db, _verses("kope", "genesis", {1: 2}))

        await sync_bible_books_from_texts("kope")

        assert "language_name" not in (await _books())["genesis"]

    async def test_testament_and_canonical_order(self, sqlite_db):
        seed_sqlite_bible_texts(
            sqlite_db,
            _verses("kope", "genesis", {1: 1}) + _verses("kope", "matthew", {1: 1}),
        )

        await sync_bible_books_from_texts("kope")

        books = await _books()
        assert books["genesis"]["metadata"] == {"testament": "old", "canonical_order": 1}
        assert books["matthew"]["metadata"] == {"testament": "new", "canonical_order": 40}

    async def test_multiple_books_each_get_own_row(self, sqlite_db):
        seed_sqlite_bible_texts(
            sqlite_db,
            _verses("english", "genesis", {1: 2}) + _verses("english", "exodus", {1: 3}),
        )

        count = await sync_bible_books_from_texts("english")

        assert count == 2
        assert set(await _books()) == {"genesis", "exodus"}

    async def test_only_the_given_language_is_synced(self, sqlite_db):
        seed_sqlite_bible_texts(
            sqlite_db,
            _verses("kope", "genesis", {1: 2}) + _verses("other", "exodus", {1: 2}),
        )

        await sync_bible_books_from_texts("kope")

        assert set(await _books()) == {"genesis"}

    async def test_no_matching_texts_yields_no_rows(self, sqlite_db):
        count = await sync_bible_books_from_texts("nonexistent_lang")

        assert count == 0
        assert await _books() == {}


class TestSyncBibleBooksUpsert:
    async def test_second_run_keeps_rows_ids_and_created_at(self, sqlite_db):
        seed_sqlite_bible_texts(sqlite_db, _verses("kope", "genesis", {1: 2}))
        await sync_bible_books_from_texts("kope")
        before = (await _books())["genesis"]

        seed_sqlite_bible_texts(sqlite_db, _verses("kope", "genesis", {2: 1}))
        await sync_bible_books_from_texts("kope")
        after = await _books()

        assert len(after) == 1
        assert after["genesis"]["id"] == before["id"]
        assert after["genesis"]["created_at"] == before["created_at"]
        assert after["genesis"]["updated_at"] != before["updated_at"]
        assert after["genesis"]["total_chapters"] == 2
        assert len(after["genesis"]["chapters"]) == 2

    async def test_other_metadata_keys_survive(self, sqlite_db):
        seed_sqlite_bible_texts(sqlite_db, _verses("kope", "genesis", {1: 2}))
        seed_sqlite_bible_books(
            sqlite_db,
            [
                {
                    "language_code": "kope",
                    "book_code": "genesis",
                    "created_at": "2020-01-01T00:00:00.000000+00:00",
                    "metadata": {"ai_model": "some-model", "canonical_order": 99},
                }
            ],
        )

        await sync_bible_books_from_texts("kope")

        genesis = (await _books())["genesis"]
        assert genesis["metadata"] == {
            "ai_model": "some-model",
            "testament": "old",
            "canonical_order": 1,
        }
        assert genesis["created_at"] == "2020-01-01T00:00:00.000000+00:00"

    async def test_db_path_reaches_only_the_given_file(self, sqlite_db, tmp_path):
        scratch = tmp_path / "scratch.sqlite3"
        await run_db(init_schema, scratch, write=True)
        seed_sqlite_bible_texts(scratch, _verses("kope", "genesis", {1: 2}))

        count = await sync_bible_books_from_texts("kope", db_path=scratch)

        assert count == 1
        assert set(await _books(db_path=scratch)) == {"genesis"}
        assert await _books() == {}


class TestSyncBibleBooksErrors:
    async def test_error_propagates_to_the_caller(self, sqlite_db):
        seed_sqlite_bible_texts(sqlite_db, _verses("kope", "genesis", {1: 2}))

        # The function imports get_all_book_codes when it runs, so patching the
        # source module reaches it.
        with (
            patch(
                "utils.usfm_parser.usfm_book_codes.get_all_book_codes",
                side_effect=RuntimeError("boom"),
            ),
            pytest.raises(RuntimeError, match="boom"),
        ):
            await sync_bible_books_from_texts("kope")
