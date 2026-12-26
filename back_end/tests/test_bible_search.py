"""
Unit tests for the Bible verse search endpoint.

The handler runs over verse rows seeded into a temporary SQLite file, called
directly (no HTTP layer). The one HTTP test uses TestClient: FastAPI validates
min_length=2 before the handler runs.

asyncio_mode = auto is set in pytest.ini — no @pytest.mark.asyncio needed.
"""

import unicodedata

from fastapi.testclient import TestClient

from main import app
from routes.bible_reader import search_bible_verses
from tests.helpers import seed_sqlite_bible_texts

# No DB needed: Query(min_length=2) rejects the request before the handler runs.
client = TestClient(app, base_url="http://localhost")


def _english(book: str, chapter: int, verse: int, text: str) -> dict:
    return {
        "language_code": "english",
        "book_code": book,
        "chapter": chapter,
        "verse": verse,
        "english_text": text,
        "translated_text": "",
    }


def _target(book: str, chapter: int, verse: int, text: str | None, code: str = "kope") -> dict:
    return {
        "language_code": code,
        "book_code": book,
        "chapter": chapter,
        "verse": verse,
        "english_text": "",
        "translated_text": text,
    }


async def test_verse_matching_both_languages_deduplicated(sqlite_db):
    """A verse matching in both languages appears once, with both texts."""
    seed_sqlite_bible_texts(
        sqlite_db,
        [
            _english("genesis", 1, 1, "In the beginning God created light."),
            _target("genesis", 1, 1, "Kope translation mentioning light."),
        ],
    )

    result = await search_bible_verses("kope", q="light", limit=50)

    assert result.count == 1
    assert len(result.results) == 1
    only = result.results[0]
    assert only.book_code == "genesis"
    assert only.english_text == "In the beginning God created light."
    assert only.translated_text == "Kope translation mentioning light."


async def test_null_translated_text_never_matches_and_does_not_crash(sqlite_db):
    """A verse with no translated text (a verse created only on the English side) is skipped."""
    seed_sqlite_bible_texts(sqlite_db, [_target("genesis", 1, 1, None)])

    result = await search_bible_verses("kope", q="beginning", limit=50)

    assert result.count == 0


async def test_limit_applied_to_combined_not_per_query(sqlite_db):
    """
    30 unique English + 30 unique target = 60 combined; limit=50 must cap at 50.
    If the limit were applied per language, the merged total would be 60.
    """
    seed_sqlite_bible_texts(
        sqlite_db,
        [_english("genesis", 1, i, f"the verse {i}") for i in range(1, 31)]
        + [_target("genesis", 2, i, f"the target {i}") for i in range(1, 31)],
    )

    result = await search_bible_verses("kope", q="the", limit=50)

    assert len(result.results) == 50
    assert result.count == 50


async def test_no_matches_returns_empty_list_not_404(sqlite_db):
    """Zero results is a 200 with an empty list, not an error state."""
    seed_sqlite_bible_texts(sqlite_db, [_english("genesis", 1, 1, "something")])

    result = await search_bible_verses("kope", q="xyzimpossible", limit=50)

    assert result.count == 0
    assert result.results == []
    assert result.query == "xyzimpossible"


async def test_metacharacters_match_literally(sqlite_db):
    """``[``, ``%`` and ``_`` are ordinary characters, not pattern syntax."""
    seed_sqlite_bible_texts(
        sqlite_db,
        [
            _target("genesis", 1, 1, "a [bracket and 50% of_it"),
            _target("genesis", 1, 2, "plain text without any"),
        ],
    )

    for query, expected in (("[b", [1]), ("50%", [1]), ("f_i", [1]), ("%", [1]), ("_", [1])):
        result = await search_bible_verses("kope", q=query, limit=50)
        assert [r.verse for r in result.results] == expected, query


async def test_english_only_match_has_no_translated_text(sqlite_db):
    """A verse matched only in English appears with translated_text=None."""
    seed_sqlite_bible_texts(
        sqlite_db, [_english("genesis", 1, 1, "In the beginning God created the heavens.")]
    )

    result = await search_bible_verses("kope", q="beginning", limit=50)

    assert result.count == 1
    assert result.results[0].english_text != ""
    assert result.results[0].translated_text is None


async def test_target_only_match_has_empty_english_text(sqlite_db):
    seed_sqlite_bible_texts(sqlite_db, [_target("genesis", 1, 1, "Kope words")])

    result = await search_bible_verses("kope", q="words", limit=50)

    assert result.results[0].english_text == ""
    assert result.results[0].translated_text == "Kope words"


async def test_case_and_unicode_folding(sqlite_db):
    """ß matches ss, and NFC matches NFD, as in the other searches."""
    seed_sqlite_bible_texts(
        sqlite_db,
        [
            _target("genesis", 1, 1, "Die Straße ist lang"),
            _target("genesis", 1, 2, unicodedata.normalize("NFD", "Café au lait")),
        ],
    )

    by_ss = await search_bible_verses("kope", q="STRASSE", limit=50)
    by_nfc = await search_bible_verses("kope", q=unicodedata.normalize("NFC", "café"), limit=50)

    assert [r.verse for r in by_ss.results] == [1]
    assert [r.verse for r in by_nfc.results] == [2]


async def test_results_are_in_canonical_book_order_not_alphabetical(sqlite_db):
    """Alphabetical SQL order would put ``1_chronicles`` before ``genesis``."""
    seed_sqlite_bible_texts(
        sqlite_db,
        [
            _target("john", 1, 1, "word match"),
            _target("1_chronicles", 1, 1, "word match"),
            _target("genesis", 2, 1, "word match"),
            _target("genesis", 1, 5, "word match"),
        ],
    )

    result = await search_bible_verses("kope", q="word", limit=50)

    assert [(r.book_code, r.chapter, r.verse) for r in result.results] == [
        ("genesis", 1, 5),
        ("genesis", 2, 1),
        ("1_chronicles", 1, 1),
        ("john", 1, 1),
    ]


async def test_cut_keeps_the_canonically_first_results(sqlite_db):
    """The cut happens after sorting, so the first books survive it."""
    seed_sqlite_bible_texts(
        sqlite_db,
        [
            _target("john", 1, 1, "word"),
            _target("genesis", 1, 1, "word"),
            _english("1_chronicles", 1, 1, "word"),
        ],
    )

    result = await search_bible_verses("kope", q="word", limit=2)

    assert [r.book_code for r in result.results] == ["genesis", "1_chronicles"]


async def test_cut_is_applied_after_both_languages_are_merged_and_sorted(sqlite_db):
    """
    SQL returns ``1_chronicles`` before ``genesis``, so a cut of each language's
    rows before sorting would keep the two ``1_chronicles`` verses and lose the
    first book.
    """
    seed_sqlite_bible_texts(
        sqlite_db,
        [
            _target("1_chronicles", 1, 1, "word"),
            _target("1_chronicles", 1, 2, "word"),
            _target("genesis", 1, 1, "word"),
        ],
    )

    result = await search_bible_verses("kope", q="word", limit=2)

    assert [(r.book_code, r.verse) for r in result.results] == [
        ("genesis", 1),
        ("1_chronicles", 1),
    ]


def test_single_character_query_rejected():
    """A query shorter than min_length=2 returns 422 before hitting the DB."""
    response = client.get("/api/verses/kope/search?q=a")
    assert response.status_code == 422
