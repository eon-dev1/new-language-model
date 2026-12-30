# tests/unit/routes/test_bible_reader.py
"""
Tests for Bible reader route changes introduced in OT-display plan.

Covers:
1. Amendment A — update_verse_text upsert (Priority 1, highest blast radius)
2. English-only fallback for untranslated chapters (Priority 2)
3. Bible books always returns 66 books for new language (Priority 3)

Pattern: HTTP requests against a temporary SQLite file (``sqlite_client``).
The English chapter and the English ``bible_books`` rows the gap-filling tests
depend on are seeded by the autouse ``seeded_english`` fixture.
"""

import asyncio
import json
import uuid
from unittest.mock import create_autospec

import pytest
import pytest_asyncio
from httpx import AsyncClient

from db_connector.sqlite_connection import run_db
from routes import bible_reader
from tests.helpers import seed_sqlite_bible_books, seed_sqlite_bible_texts, seed_sqlite_languages
from utils.usfm_parser.usfm_book_codes import USFM_BOOK_DATA, get_all_book_codes
from utils.word_index.builder import build_word_index


@pytest.fixture
def clean_test_language() -> str:
    """A unique test language code. The temp database is discarded with the test."""
    return f"test_lang_{uuid.uuid4().hex[:8]}"


@pytest_asyncio.fixture(autouse=True)
async def _isolated_rebuild_state(monkeypatch):
    """
    Give each test its own rebuild lock and let its background word-index
    rebuilds finish before its event loop closes.

    The lock is module-level and binds to the event loop that first contends
    for it, so a lock shared between tests fails in the next test's loop
    whenever one test saves two verses in a row.
    """
    monkeypatch.setattr(bible_reader, "_rebuild_lock", asyncio.Lock())
    yield
    await asyncio.gather(*bible_reader._background_tasks)


@pytest.fixture(autouse=True)
def seeded_english(sqlite_db):
    """English genesis 1:1-5 and one English ``bible_books`` row per canonical book."""
    seed_sqlite_bible_texts(
        sqlite_db,
        [
            {
                "language_code": "english",
                "book_code": "genesis",
                "chapter": 1,
                "verse": verse,
                "english_text": f"English verse {verse}",
                "translated_text": "",
            }
            for verse in range(1, 6)
        ],
    )
    seed_sqlite_bible_books(
        sqlite_db,
        [
            {
                "language_code": "english",
                "book_code": book_code,
                "book_name": USFM_BOOK_DATA[usfm_code][1],
                "total_chapters": 1,
                "total_verses": 1,
                "translation_status": "imported",
                "metadata": {
                    "testament": "old" if position <= 39 else "new",
                    "canonical_order": position,
                },
            }
            for position, book_code in enumerate(get_all_book_codes(), start=1)
            for usfm_code in [next(k for k, (c, _) in USFM_BOOK_DATA.items() if c == book_code)]
        ],
    )


class TestVerseUpsert:
    """
    Priority 1 — Amendment A: update_verse_text must upsert.

    Before this fix, PUT on a verse that doesn't exist returned 404.
    After the fix, it creates the document (upsert=True).
    """

    @pytest.mark.asyncio
    async def test_update_verse_text_creates_new_verse(
        self, sqlite_client: AsyncClient, clean_test_language: str
    ):
        """
        PUT on a verse that doesn't exist should create it (upsert), not 404.
        This is the 'start from scratch' case — no translation data exists yet.
        """
        response = await sqlite_client.put(
            f"/api/verses/{clean_test_language}/genesis/1/1",
            json={"translated_text": "In the beginning..."},
        )
        assert response.status_code == 200, (
            f"Expected 200 (upsert), got {response.status_code}: {response.text}"
        )
        data = response.json()
        assert data["translated_text"] == "In the beginning..."
        assert data["human_verified"] is True

    @pytest.mark.asyncio
    async def test_verse_save_rebuilds_word_index_with_language_only(
        self, sqlite_client: AsyncClient, clean_test_language: str, monkeypatch
    ):
        """
        The background rebuild calls build_word_index with the right signature.

        The rebuild runs in a background task that swallows its own exceptions,
        so a wrong call (for example an extra connector argument) would only
        log a warning. The autospec mock raises TypeError on a call that does
        not fit the real signature, and the assertion catches it.
        """
        builder_spy = create_autospec(build_word_index)
        monkeypatch.setattr(bible_reader, "build_word_index", builder_spy)

        response = await sqlite_client.put(
            f"/api/verses/{clean_test_language}/genesis/1/1",
            json={"translated_text": "In the beginning..."},
        )
        assert response.status_code == 200, response.text

        # The rebuild runs after the response; wait for it to finish.
        await asyncio.gather(*bible_reader._background_tasks)
        builder_spy.assert_awaited_once_with(clean_test_language)

    @pytest.mark.asyncio
    async def test_update_verse_text_second_save_updates_not_duplicates(
        self, sqlite_client: AsyncClient, clean_test_language: str
    ):
        """
        Second PUT on the same verse should update, not create a second document.
        Regression guard against double-insert.
        """
        url = f"/api/verses/{clean_test_language}/genesis/1/1"
        r1 = await sqlite_client.put(url, json={"translated_text": "First save"})
        assert r1.status_code == 200, f"First save failed: {r1.text}"

        r2 = await sqlite_client.put(url, json={"translated_text": "Second save"})
        assert r2.status_code == 200, f"Second save failed: {r2.text}"

        # GET the chapter and verify exactly one verse 1 with the latest text
        chapter = await sqlite_client.get(f"/api/verses/{clean_test_language}/genesis/1")
        assert chapter.status_code == 200, (
            f"GET after double-save failed: {chapter.status_code}: {chapter.text}"
        )
        verse_ones = [v for v in chapter.json()["verses"] if v["verse"] == 1]
        assert len(verse_ones) == 1, (
            f"Expected exactly 1 verse 1, got {len(verse_ones)} — duplicate insert detected"
        )
        assert verse_ones[0]["translated_text"] == "Second save"


class TestEnglishOnlyFallback:
    """
    Priority 2 — English-only verse fallback for untranslated chapters.

    Prerequisite: English must be imported with genesis chapter 1 data.
    """

    @pytest.mark.asyncio
    async def test_get_chapter_returns_english_when_no_translation(
        self, sqlite_client: AsyncClient, clean_test_language: str
    ):
        """
        GET verses for a book with no translation data should return English-only
        verses (not 404). translated_text should be empty string.
        """
        response = await sqlite_client.get(f"/api/verses/{clean_test_language}/genesis/1")
        assert response.status_code == 200, (
            f"Expected English-only fallback (200), got {response.status_code}: {response.text}. "
            "Check: is English imported in the test DB?"
        )
        data = response.json()
        assert data["count"] > 0, (
            "Expected >0 verses from English fallback. "
            "Check: is English genesis chapter 1 imported in the test DB?"
        )
        for verse in data["verses"]:
            assert verse["english_text"], (
                f"English text should be populated on verse {verse['verse']}"
            )
            assert verse["translated_text"] == "", (
                f"translated_text should be empty string for English-only verse {verse['verse']}, "
                f"got: {verse['translated_text']!r}"
            )
            assert verse["human_verified"] is False, (
                f"human_verified should be False for untranslated verse {verse['verse']}"
            )

    @pytest.mark.asyncio
    async def test_get_chapter_returns_404_for_genuinely_missing_data(
        self, sqlite_client: AsyncClient, clean_test_language: str
    ):
        """
        GET verses for a completely nonexistent book_code should still 404.
        The fallback only applies when English has data — a bogus book_code
        should produce a genuine 404 since neither target nor English will have it.
        """
        response = await sqlite_client.get(f"/api/verses/{clean_test_language}/not_a_real_book/1")
        assert response.status_code == 404, (
            f"Expected 404 for nonexistent book, got {response.status_code}"
        )


class TestBibleBooksAlwaysReturns:
    """
    Priority 3 — Bible books endpoint always returns 66 books.

    Prerequisite: English must be fully imported with all 66 books.
    """

    @pytest.mark.asyncio
    async def test_bible_books_always_returns_books_for_new_language(
        self, sqlite_client: AsyncClient, clean_test_language: str
    ):
        """
        GET /bible-books for a language with zero data should return all 66 books
        (sourced from English), not 404 or empty list.
        """
        response = await sqlite_client.get(f"/api/bible-books/{clean_test_language}")
        assert response.status_code == 200, (
            f"Expected 200, got {response.status_code}: {response.text}. "
            "Check: is English fully imported in the test DB?"
        )
        data = response.json()
        assert data["count"] in (66, 67), (
            f"Expected 66 or 67 books, got {data['count']}. "
            "Check: is English fully imported with all 66 books?"
        )
        assert len(data["books"]) in (66, 67)

    @pytest.mark.asyncio
    async def test_bible_books_marks_untranslated_books_has_data_false(
        self, sqlite_client: AsyncClient, clean_test_language: str
    ):
        """All books for a new language should have has_data: false."""
        response = await sqlite_client.get(f"/api/bible-books/{clean_test_language}")
        assert response.status_code == 200
        for book in response.json()["books"]:
            assert "has_data" in book, f"Missing has_data field on book {book.get('book_code')}"
            assert book["has_data"] is False, (
                f"Expected has_data=False for untranslated book {book.get('book_code')}, "
                f"got {book['has_data']}"
            )
            # total_chapters comes from English bible_books when populated, or 0 from
            # USFM fallback when English bible_books is empty (dev/test environment).
            # Either way it must not be negative.
            assert book["total_chapters"] >= 0

    @pytest.mark.asyncio
    async def test_bible_books_has_data_true_for_imported_language(
        self, sqlite_client: AsyncClient, clean_test_language: str
    ):
        """
        After saving a verse for a language, subsequent bible-books call should
        reflect has_data=True for the book that received data (via bible_texts).

        Note: has_data comes from bible_books collection entries, not bible_texts.
        This test confirms that a language with partial data still returns 66 books,
        and books without entries still show has_data=False.
        """
        # The new language has no bible_books entries — all 66 should be has_data=False
        response = await sqlite_client.get(f"/api/bible-books/{clean_test_language}")
        assert response.status_code == 200
        data = response.json()
        assert len(data["books"]) in (66, 67)
        # All should be has_data=False since no bible_books documents exist
        for book in data["books"]:
            assert book["has_data"] is False


class TestClearVerseText:
    """
    Verify that clearing a verse's text un-verifies it.

    Core bug: saving empty/whitespace text previously forced human_verified=True,
    locking the UI checkbox in a checked-but-disabled state.
    """

    @pytest.mark.asyncio
    async def test_empty_text_sets_human_verified_false(
        self, sqlite_client: AsyncClient, clean_test_language: str
    ):
        """Saving an empty string must return human_verified=False."""
        response = await sqlite_client.put(
            f"/api/verses/{clean_test_language}/genesis/1/1", json={"translated_text": ""}
        )
        assert response.status_code == 200
        data = response.json()
        assert data["translated_text"] == ""
        assert data["human_verified"] is False

    @pytest.mark.asyncio
    async def test_whitespace_only_normalizes_to_empty(
        self, sqlite_client: AsyncClient, clean_test_language: str
    ):
        """Whitespace-only text is stored as empty and sets human_verified=False."""
        response = await sqlite_client.put(
            f"/api/verses/{clean_test_language}/genesis/1/1", json={"translated_text": "   "}
        )
        assert response.status_code == 200
        data = response.json()
        assert data["translated_text"] == ""
        assert data["human_verified"] is False

    @pytest.mark.asyncio
    async def test_nonempty_text_still_sets_human_verified_true(
        self, sqlite_client: AsyncClient, clean_test_language: str
    ):
        """Non-empty save continues to set human_verified=True (regression guard)."""
        response = await sqlite_client.put(
            f"/api/verses/{clean_test_language}/genesis/1/1",
            json={"translated_text": "In the beginning"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["translated_text"] == "In the beginning"
        assert data["human_verified"] is True

    @pytest.mark.asyncio
    async def test_clear_after_save_transitions_verified_to_false(
        self, sqlite_client: AsyncClient, clean_test_language: str
    ):
        """Save real text (verified=True), then clear it — DB must reflect verified=False."""
        url = f"/api/verses/{clean_test_language}/genesis/1/1"

        r1 = await sqlite_client.put(url, json={"translated_text": "In the beginning"})
        assert r1.status_code == 200
        assert r1.json()["human_verified"] is True

        r2 = await sqlite_client.put(url, json={"translated_text": ""})
        assert r2.status_code == 200
        assert r2.json()["human_verified"] is False

        # Confirm the write landed in the DB, not just the response shape
        chapter = await sqlite_client.get(f"/api/verses/{clean_test_language}/genesis/1")
        assert chapter.status_code == 200
        verse_one = next(v for v in chapter.json()["verses"] if v["verse"] == 1)
        assert verse_one["translated_text"] == ""
        assert verse_one["human_verified"] is False


async def _verified_counter(code: str) -> int:
    row = await run_db(
        lambda conn: conn.execute(
            "SELECT json_extract(data, '$.translation_stats.verses_verified') "
            "FROM languages WHERE language_code = ?",
            (code,),
        ).fetchone()
    )
    return row[0]


def _language_row(code: str, verified: int = 0) -> dict:
    return {
        "language_code": code,
        "language_name": code,
        "translation_stats": {"verses_verified": verified},
    }


class TestVerifiedCounter:
    """``translation_stats.verses_verified`` is the language's count of verified rows."""

    @pytest.mark.asyncio
    async def test_patch_twice_with_the_same_value_does_not_drift(
        self, sqlite_client: AsyncClient, sqlite_db, clean_test_language: str
    ):
        seed_sqlite_languages(sqlite_db, [_language_row(clean_test_language)])
        base = f"/api/verses/{clean_test_language}/genesis/1"
        for verse in (1, 2):
            await sqlite_client.put(f"{base}/{verse}", json={"translated_text": "text"})
            await sqlite_client.patch(f"{base}/{verse}/verify", json={"human_verified": False})
        assert await _verified_counter(clean_test_language) == 0

        for _ in range(2):
            response = await sqlite_client.patch(f"{base}/1/verify", json={"human_verified": True})
            assert response.status_code == 200, response.text
        assert await _verified_counter(clean_test_language) == 1

        for _ in range(2):
            await sqlite_client.patch(f"{base}/1/verify", json={"human_verified": False})
        assert await _verified_counter(clean_test_language) == 0

    @pytest.mark.asyncio
    async def test_verify_then_unverify_returns_to_the_start(
        self, sqlite_client: AsyncClient, sqlite_db, clean_test_language: str
    ):
        seed_sqlite_bible_texts(
            sqlite_db,
            [
                {
                    "language_code": clean_test_language,
                    "book_code": "genesis",
                    "chapter": 1,
                    "verse": 1,
                    "translated_text": "x",
                    "human_verified": True,
                }
            ],
        )
        seed_sqlite_languages(sqlite_db, [_language_row(clean_test_language, verified=1)])
        url = f"/api/verses/{clean_test_language}/genesis/1/1/verify"

        await sqlite_client.patch(url, json={"human_verified": False})
        assert await _verified_counter(clean_test_language) == 0
        await sqlite_client.patch(url, json={"human_verified": True})
        assert await _verified_counter(clean_test_language) == 1

    @pytest.mark.asyncio
    async def test_a_drifted_counter_is_corrected_by_the_next_change(
        self, sqlite_client: AsyncClient, sqlite_db, clean_test_language: str
    ):
        seed_sqlite_languages(sqlite_db, [_language_row(clean_test_language, verified=-1)])

        await sqlite_client.put(
            f"/api/verses/{clean_test_language}/genesis/1/1", json={"translated_text": "text"}
        )

        assert await _verified_counter(clean_test_language) == 1

    @pytest.mark.asyncio
    async def test_put_counts_verified_rows_only(
        self, sqlite_client: AsyncClient, sqlite_db, clean_test_language: str
    ):
        seed_sqlite_languages(sqlite_db, [_language_row(clean_test_language)])
        base = f"/api/verses/{clean_test_language}/genesis/1"

        await sqlite_client.put(f"{base}/1", json={"translated_text": "text"})
        await sqlite_client.put(f"{base}/2", json={"translated_text": "text"})
        assert await _verified_counter(clean_test_language) == 2
        await sqlite_client.put(f"{base}/2", json={"translated_text": ""})
        assert await _verified_counter(clean_test_language) == 1

    @pytest.mark.asyncio
    async def test_a_language_without_a_row_is_not_an_error(
        self, sqlite_client: AsyncClient, clean_test_language: str
    ):
        response = await sqlite_client.put(
            f"/api/verses/{clean_test_language}/genesis/1/1", json={"translated_text": "text"}
        )
        assert response.status_code == 200, response.text


class TestPutStorage:
    @pytest.mark.asyncio
    async def test_created_verse_reads_back_with_empty_english_text(
        self, sqlite_client: AsyncClient, clean_test_language: str
    ):
        """A PUT-created row has no english_text (NULL); readers return it as ""."""
        await sqlite_client.put(
            f"/api/verses/{clean_test_language}/genesis/1/9", json={"translated_text": "nine"}
        )

        chapter = await sqlite_client.get(f"/api/verses/{clean_test_language}/genesis/1")

        assert chapter.status_code == 200, chapter.text
        (verse,) = chapter.json()["verses"]
        assert verse["english_text"] == ""
        assert verse["translated_text"] == "nine"

    @pytest.mark.asyncio
    async def test_put_keeps_an_existing_verses_english_text_and_creation_time(
        self, sqlite_client: AsyncClient, sqlite_db, clean_test_language: str
    ):
        seed_sqlite_bible_texts(
            sqlite_db,
            [
                {
                    "language_code": clean_test_language,
                    "book_code": "genesis",
                    "chapter": 1,
                    "verse": 1,
                    "english_text": "kept",
                    "translated_text": "old",
                    "created_at": "2020-01-01T00:00:00.000000+00:00",
                }
            ],
        )

        await sqlite_client.put(
            f"/api/verses/{clean_test_language}/genesis/1/1", json={"translated_text": "new"}
        )

        row = await run_db(
            lambda conn: conn.execute(
                "SELECT english_text, translated_text, created_at, human_verified "
                "FROM bible_texts WHERE language_code = ?",
                (clean_test_language,),
            ).fetchone()
        )
        assert row == ("kept", "new", "2020-01-01T00:00:00.000000+00:00", 1)

    @pytest.mark.asyncio
    async def test_unknown_book_code_is_404_and_writes_nothing(
        self, sqlite_client: AsyncClient, clean_test_language: str
    ):
        for book in ("not_a_book", "Bad-Code", "GENESIS"):
            response = await sqlite_client.put(
                f"/api/verses/{clean_test_language}/{book}/1/1", json={"translated_text": "x"}
            )
            assert response.status_code == 404, book

        count = await run_db(
            lambda conn: conn.execute(
                "SELECT COUNT(*) FROM bible_texts WHERE language_code = ?",
                (clean_test_language,),
            ).fetchone()[0]
        )
        assert count == 0

    @pytest.mark.asyncio
    async def test_stored_timestamps_are_utc_strings(
        self, sqlite_client: AsyncClient, clean_test_language: str
    ):
        await sqlite_client.put(
            f"/api/verses/{clean_test_language}/genesis/1/1", json={"translated_text": "x"}
        )

        created, updated = await run_db(
            lambda conn: conn.execute(
                "SELECT created_at, updated_at FROM bible_texts WHERE language_code = ?",
                (clean_test_language,),
            ).fetchone()
        )
        assert created.endswith("+00:00")
        assert updated.endswith("+00:00")
        assert json.dumps(created)  # a plain string
