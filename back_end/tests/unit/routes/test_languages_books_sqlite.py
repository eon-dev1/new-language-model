# tests/unit/routes/test_languages_books_sqlite.py
"""
SQLite-backed tests for GET /api/languages and GET /api/bible-books/{language}:
the display-name rule, the testament split and the fallbacks.
"""

import uuid

import pytest
from httpx import AsyncClient

from tests.helpers import seed_sqlite_bible_books, seed_sqlite_bible_texts, seed_sqlite_languages


def _verse(code: str, book: str, verse: int, *, name=None, verified=False, text="x") -> dict:
    return {
        "language_code": code,
        "book_code": book,
        "chapter": 1,
        "verse": verse,
        "translated_text": text,
        "human_verified": verified,
        "language_name": name,
    }


async def _listed(client: AsyncClient) -> dict[str, dict]:
    languages = (await client.get("/api/languages")).json()["languages"]
    return {entry["language_code"]: entry for entry in languages}


class TestLanguageDisplayName:
    @pytest.mark.asyncio
    async def test_name_comes_from_the_language_row_not_the_verse_rows(
        self, sqlite_client: AsyncClient, sqlite_db
    ):
        """The live shape: English verse rows carry both ``English`` and ``english``."""
        seed_sqlite_bible_texts(
            sqlite_db,
            [
                _verse("english", "genesis", 1, name="English"),
                _verse("english", "genesis", 2, name="English"),
                _verse("english", "1_enoch", 1, name="english"),
            ],
        )
        seed_sqlite_languages(sqlite_db, [{"language_code": "english", "language_name": "English"}])

        assert (await _listed(sqlite_client))["english"]["language_name"] == "English"

    @pytest.mark.asyncio
    async def test_a_language_name_that_differs_from_the_verse_rows_wins(
        self, sqlite_client: AsyncClient, sqlite_db
    ):
        seed_sqlite_bible_texts(sqlite_db, [_verse("kope", "genesis", 1, name="Old Spelling")])
        seed_sqlite_languages(sqlite_db, [{"language_code": "kope", "language_name": "Kope"}])

        assert (await _listed(sqlite_client))["kope"]["language_name"] == "Kope"

    @pytest.mark.asyncio
    async def test_missing_empty_or_absent_name_gives_the_code(
        self, sqlite_client: AsyncClient, sqlite_db
    ):
        seed_sqlite_bible_texts(
            sqlite_db,
            [
                _verse("null_name", "genesis", 1, name="Verse Name"),
                _verse("empty_name", "genesis", 1, name="Verse Name"),
                _verse("no_row", "genesis", 1, name="Verse Name"),
            ],
        )
        seed_sqlite_languages(
            sqlite_db,
            [
                {"language_code": "null_name", "language_name": None},
                {"language_code": "empty_name", "language_name": ""},
            ],
        )

        listed = await _listed(sqlite_client)

        assert listed["null_name"]["language_name"] == "null_name"
        assert listed["empty_name"]["language_name"] == "empty_name"
        assert listed["no_row"]["language_name"] == "no_row"

    @pytest.mark.asyncio
    async def test_list_is_sorted_by_the_displayed_name(
        self, sqlite_client: AsyncClient, sqlite_db
    ):
        seed_sqlite_bible_texts(
            sqlite_db,
            [_verse("aaa", "genesis", 1), _verse("bbb", "genesis", 1), _verse("ccc", "genesis", 1)],
        )
        seed_sqlite_languages(
            sqlite_db,
            [
                {"language_code": "aaa", "language_name": "Zulu"},
                {"language_code": "bbb", "language_name": "Apple"},
            ],
        )

        languages = (await sqlite_client.get("/api/languages")).json()["languages"]

        assert [entry["language_name"] for entry in languages] == ["Apple", "Zulu", "ccc"]


class TestLanguageCounts:
    @pytest.mark.asyncio
    async def test_testament_split_and_verified_counts(self, sqlite_client: AsyncClient, sqlite_db):
        seed_sqlite_bible_texts(
            sqlite_db,
            [
                _verse("kope", "genesis", 1, verified=True),
                _verse("kope", "genesis", 2),
                _verse("kope", "genesis", 3),
                _verse("kope", "genesis", 4),
                _verse("kope", "matthew", 1, verified=True),
                _verse("kope", "matthew", 2, verified=True),
                _verse("kope", "matthew", 3),
                _verse("other", "john", 1),
            ],
        )

        entry = (await _listed(sqlite_client))["kope"]

        assert entry["total_verses"] == 7
        assert entry["verified_count"] == 3
        assert entry["verification_progress"] == {
            "old_testament": 25.0,
            "new_testament": (2 / 3) * 100,
            "total": (3 / 7) * 100,
        }

    @pytest.mark.asyncio
    async def test_a_language_with_nothing_verified_reports_zero(
        self, sqlite_client: AsyncClient, sqlite_db
    ):
        seed_sqlite_bible_texts(sqlite_db, [_verse("kope", "genesis", 1)])

        progress = (await _listed(sqlite_client))["kope"]["verification_progress"]

        assert progress == {"old_testament": 0.0, "new_testament": 0.0, "total": 0.0}

    @pytest.mark.asyncio
    async def test_1_enoch_counts_as_new_testament(self, sqlite_client: AsyncClient, sqlite_db):
        """Pinned current behavior: only the 39 Old Testament codes count as OT."""
        seed_sqlite_bible_texts(
            sqlite_db,
            [_verse("kope", "1_enoch", 1, verified=True), _verse("kope", "genesis", 1)],
        )

        progress = (await _listed(sqlite_client))["kope"]["verification_progress"]

        assert progress["new_testament"] == 100.0
        assert progress["old_testament"] == 0.0

    @pytest.mark.asyncio
    async def test_flags(self, sqlite_client: AsyncClient, sqlite_db):
        seed_sqlite_bible_texts(
            sqlite_db, [_verse("english", "genesis", 1), _verse("kope", "genesis", 1)]
        )

        listed = await _listed(sqlite_client)

        assert listed["english"]["is_base_language"] is True
        assert listed["kope"]["is_base_language"] is False
        assert listed["kope"]["status"] == "active"

    @pytest.mark.asyncio
    async def test_empty_database_lists_nothing(self, sqlite_client: AsyncClient, sqlite_db):
        body = (await sqlite_client.get("/api/languages")).json()

        assert body == {"languages": [], "count": 0}


def _english_books() -> list[dict]:
    return [
        {
            "language_code": "english",
            "book_code": code,
            "book_name": name,
            "total_chapters": chapters,
            "total_verses": verses,
            "metadata": {"testament": testament, "canonical_order": order},
        }
        for code, name, chapters, verses, testament, order in (
            ("genesis", "Genesis", 50, 1533, "old", 1),
            ("exodus", "Exodus", 40, 1213, "old", 2),
            ("matthew", "Matthew", 28, 1071, "new", 40),
        )
    ]


class TestBibleBooks:
    @pytest.mark.asyncio
    async def test_language_rows_win_and_the_rest_fill_from_english(
        self, sqlite_client: AsyncClient, sqlite_db
    ):
        seed_sqlite_bible_books(sqlite_db, _english_books())
        seed_sqlite_bible_books(
            sqlite_db,
            [
                {
                    "language_code": "kope",
                    "book_code": "genesis",
                    "book_name": "Kope Genesis",
                    "total_chapters": 2,
                    "total_verses": 9,
                    "translation_status": "imported",
                    "chapters": [{"chapter": 1, "verse_count": 9}],
                    "created_at": "2024-01-01T00:00:00.000000+00:00",
                    "metadata": {
                        "testament": "old",
                        "canonical_order": 1,
                        "ai_model": "hidden",
                    },
                }
            ],
        )

        books = {
            b["book_code"]: b
            for b in (await sqlite_client.get("/api/bible-books/kope")).json()["books"]
        }

        assert books["genesis"] == {
            "book_code": "genesis",
            "book_name": "Kope Genesis",
            "total_chapters": 2,
            "total_verses": 9,
            "translation_status": "imported",
            "metadata": {"testament": "old", "canonical_order": 1},
            "has_data": True,
        }
        assert books["exodus"] == {
            "book_code": "exodus",
            "book_name": "Exodus",
            "total_chapters": 40,
            "total_verses": 1213,
            "translation_status": "not_started",
            "metadata": {"testament": "old", "canonical_order": 2},
            "has_data": False,
        }

    @pytest.mark.asyncio
    async def test_books_are_derived_from_verse_rows_when_there_are_no_book_rows(
        self, sqlite_client: AsyncClient, sqlite_db
    ):
        seed_sqlite_bible_books(sqlite_db, _english_books())
        seed_sqlite_bible_texts(
            sqlite_db,
            [
                _verse("kope", "matthew", 1),
                _verse("kope", "genesis", 1),
                _verse("kope", "genesis", 2),
                {**_verse("kope", "genesis", 1), "chapter": 2},
            ],
        )

        books = (await sqlite_client.get("/api/bible-books/kope")).json()["books"]

        assert [(b["book_code"], b["has_data"]) for b in books][:3] == [
            ("genesis", True),
            ("exodus", False),
            ("matthew", True),
        ]
        genesis = books[0]
        assert genesis["book_name"] == "genesis"
        assert genesis["total_chapters"] == 2
        assert genesis["total_verses"] == 3
        assert genesis["translation_status"] == "imported"

    @pytest.mark.asyncio
    async def test_the_english_fill_uses_only_english_rows(
        self, sqlite_client: AsyncClient, sqlite_db
    ):
        seed_sqlite_bible_books(sqlite_db, _english_books())
        seed_sqlite_bible_books(
            sqlite_db,
            [
                {
                    "language_code": "other",
                    "book_code": "exodus",
                    "book_name": "Other Exodus",
                    "total_chapters": 1,
                    "total_verses": 1,
                    "metadata": {"canonical_order": 2},
                }
            ],
        )

        books = {
            b["book_code"]: b
            for b in (await sqlite_client.get("/api/bible-books/kope")).json()["books"]
        }

        assert books["exodus"]["book_name"] == "Exodus"

    @pytest.mark.asyncio
    async def test_without_english_rows_the_usfm_names_fill_in(
        self, sqlite_client: AsyncClient, sqlite_db
    ):
        books = (await sqlite_client.get(f"/api/bible-books/test_{uuid.uuid4().hex[:6]}")).json()[
            "books"
        ]

        assert books[0]["book_code"] == "genesis"
        assert books[0]["book_name"] == "Genesis"
        assert books[0]["has_data"] is False
        assert books[0]["metadata"] == {"testament": "old", "canonical_order": 1}
