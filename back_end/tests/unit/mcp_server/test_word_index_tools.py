"""
Tests for mcp_server/tools/word_index.py, the computed ``in_dictionary`` flag,
and language-code case handling across the dictionary, word-index and
phrase-index tools.

Word-index rows are seeded directly (no rebuild), so ``in_dictionary`` can only
change through the dictionary's entries, which the tools read on every query.
"""

import sqlite3
from collections.abc import AsyncGenerator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from mcp_server.tools.dictionary import (
    get_dictionary_entry,
    list_dictionary_entries,
    upsert_dictionary_entries,
)
from mcp_server.tools.phrase_index import get_phrase_context
from mcp_server.tools.word_index import (
    get_word_frequency_list,
    get_word_index,
    get_words_not_in_dictionary,
)
from tests.helpers import (
    seed_sqlite_bible_texts,
    seed_sqlite_dictionaries,
    seed_sqlite_phrase_index,
    seed_sqlite_word_index,
)

_FIRST_SEEN = {"book_code": "genesis", "chapter": 1, "verse": 3}


def _word(word: str, total_count: int, language_code: str = "bughotu") -> dict:
    return {
        "language_code": language_code,
        "word": word,
        "total_count": total_count,
        "book_count": 1,
        "chapter_count": 1,
        "occurrences": [
            {
                "book_code": "genesis",
                "chapter": 1,
                "verse": 3,
                "position": 0,
                "context_snippet": word,
            }
        ],
        "first_seen": _FIRST_SEEN,
    }


@pytest_asyncio.fixture
async def http_client(mock_mcp_db) -> AsyncGenerator[AsyncClient]:
    """HTTP client over the app, sharing the test's SQLite file with the tools."""
    from main import app

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://localhost") as client:
        yield client


async def _flag(word: str) -> tuple[bool, bool]:
    """(in_dictionary from get_word_index, whether word is in the not-in-dictionary list)."""
    looked_up = await get_word_index("bughotu", word)
    missing = await get_words_not_in_dictionary("bughotu", min_frequency=1)
    return looked_up["in_dictionary"], word in [w["word"] for w in missing["words"]]


class TestWordIndexLookups:
    @pytest.mark.asyncio
    async def test_get_word_index_decoded_types_and_normalized_lookup(self, mock_mcp_db, sqlite_db):
        seed_sqlite_word_index(sqlite_db, [_word("na", 4)])

        result = await get_word_index("bughotu", "  NA ")

        assert result["word"] == "na"
        assert result["total_count"] == 4
        assert result["first_seen"] == _FIRST_SEEN
        assert isinstance(result["occurrences"], list)
        assert result["occurrences"][0]["context_snippet"] == "na"
        assert result["occurrences_returned"] == 1
        assert result["in_dictionary"] is False

    @pytest.mark.asyncio
    async def test_get_word_index_not_found_payload(self, mock_mcp_db):
        result = await get_word_index("bughotu", "Missing")

        assert result["word"] == "missing"
        assert result["total_count"] == 0
        assert result["in_dictionary"] is False
        assert result["occurrences"] == []

    @pytest.mark.asyncio
    async def test_frequency_ties_broken_by_word(self, mock_mcp_db, sqlite_db):
        # Tied words inserted in reverse alphabetical order, so insertion order
        # cannot produce the expected order by accident.
        seed_sqlite_word_index(
            sqlite_db, [_word("zeta", 5), _word("beta", 5), _word("alpha", 5), _word("top", 9)]
        )

        frequency = await get_word_frequency_list("bughotu")
        missing = await get_words_not_in_dictionary("bughotu", min_frequency=1)

        expected = ["top", "alpha", "beta", "zeta"]
        assert [w["word"] for w in frequency["words"]] == expected
        assert [w["word"] for w in missing["words"]] == expected
        assert all(type(w["in_dictionary"]) is bool for w in frequency["words"])
        assert missing["words"][0]["first_seen"] == _FIRST_SEEN

    @pytest.mark.asyncio
    async def test_min_frequency_filter(self, mock_mcp_db, sqlite_db):
        seed_sqlite_word_index(sqlite_db, [_word("rare", 2), _word("common", 3)])

        missing = await get_words_not_in_dictionary("bughotu", min_frequency=3)

        assert [w["word"] for w in missing["words"]] == ["common"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("below_one", [0, -1])
    async def test_limits_below_one_use_defaults(self, mock_mcp_db, sqlite_db, below_one):
        # 501 words: more than either default, so "unlimited" (SQLite's LIMIT -1)
        # and "nothing" (LIMIT 0) are both distinguishable from the default.
        seed_sqlite_word_index(sqlite_db, [_word(f"w{i:03d}", 1) for i in range(501)])

        frequency = await get_word_frequency_list("bughotu", top_n=below_one)
        missing = await get_words_not_in_dictionary("bughotu", min_frequency=1, limit=below_one)

        assert frequency["count"] == 500
        assert frequency["top_n"] == 500
        assert missing["count"] == 100


class TestInDictionaryComputedOnRead:
    @pytest.mark.asyncio
    async def test_flag_follows_dictionary_edits(self, mock_mcp_db, sqlite_db, http_client):
        seed_sqlite_word_index(sqlite_db, [_word("na", 4), _word("god", 3)])

        assert await _flag("na") == (False, True)

        # Added through the REST route.
        response = await http_client.post(
            "/api/dictionary/bughotu/entries", json={"word": "Na", "definition": "the"}
        )
        assert response.status_code == 200
        assert await _flag("na") == (True, False)

        # Added through the upsert tool.
        assert await _flag("god") == (False, True)
        await upsert_dictionary_entries("bughotu", [{"word": "God", "definition": "God"}])
        assert await _flag("god") == (True, False)

        frequency = await get_word_frequency_list("bughotu")
        assert {w["word"]: w["in_dictionary"] for w in frequency["words"]} == {
            "na": True,
            "god": True,
        }

        # Removed through the REST route.
        response = await http_client.post(
            "/api/dictionary/bughotu/entries/delete", json={"words": ["na"]}
        )
        assert response.status_code == 200
        assert await _flag("na") == (False, True)

    @pytest.mark.asyncio
    async def test_entry_in_another_language_does_not_count(self, mock_mcp_db, sqlite_db):
        seed_sqlite_word_index(sqlite_db, [_word("na", 4)])
        seed_sqlite_dictionaries(
            sqlite_db,
            [
                {
                    "language_code": "kope",
                    "entries": [{"word": "na", "definition": "other language"}],
                }
            ],
        )

        assert await _flag("na") == (False, True)
        frequency = await get_word_frequency_list("bughotu")
        assert frequency["words"][0]["in_dictionary"] is False


class TestMixedCaseLanguageCode:
    """Each tool treats ``Bughotu`` exactly like ``bughotu``."""

    @pytest_asyncio.fixture
    async def seeded(self, mock_mcp_db, sqlite_db):
        seed_sqlite_word_index(sqlite_db, [_word("na", 4), _word("god", 3)])
        seed_sqlite_dictionaries(
            sqlite_db,
            [{"language_code": "bughotu", "entries": [{"word": "god", "definition": "God"}]}],
        )
        verse_text = "na god ke taram"
        seed_sqlite_bible_texts(
            sqlite_db,
            [
                {
                    "language_code": "bughotu",
                    "book_code": "genesis",
                    "chapter": 1,
                    "verse": verse,
                    "translated_text": verse_text,
                    "human_verified": True,
                }
                for verse in (1, 2)
            ],
        )
        seed_sqlite_phrase_index(
            sqlite_db,
            [
                {
                    "language_code": "bughotu",
                    "phrase": verse_text,
                    "n": 4,
                    "df": 2,
                    "min_word_df": 2,
                    "locations": [
                        {"book_code": "genesis", "chapter": 1, "verse": 1},
                        {"book_code": "genesis", "chapter": 1, "verse": 2},
                    ],
                }
            ],
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "call",
        [
            pytest.param(list_dictionary_entries, id="list_entries"),
            pytest.param(lambda code: get_dictionary_entry(code, "god"), id="get_entry"),
            pytest.param(lambda code: get_word_index(code, "na"), id="get_word_index"),
            pytest.param(
                lambda code: get_words_not_in_dictionary(code, min_frequency=1),
                id="not_in_dictionary",
            ),
            pytest.param(get_word_frequency_list, id="frequency"),
            pytest.param(
                lambda code: get_phrase_context(code, "Na God ke taram"),
                id="phrase_context",
            ),
        ],
    )
    async def test_read_tools_match_lowercase(self, seeded, call):
        lowercase = await call("bughotu")
        mixed = await call("Bughotu")

        assert "error" not in lowercase
        assert mixed == lowercase

    @pytest.mark.asyncio
    async def test_phrase_context_finds_the_phrase(self, seeded):
        """Guards the comparison above against two equally empty results."""
        result = await get_phrase_context("Bughotu", "Na God ke taram")
        assert [p["phrase"] for p in result["phrases"]] == ["na god ke taram"]

    @pytest.mark.asyncio
    async def test_upsert_uses_one_dictionary(self, seeded, sqlite_db):
        mixed = await upsert_dictionary_entries("Bughotu", [{"word": "ke", "definition": "and"}])
        lowercase = await upsert_dictionary_entries(
            "bughotu", [{"word": "ke", "definition": "and then"}]
        )

        assert (mixed["created"], lowercase["updated"]) == (1, 1)
        assert mixed["total"] == lowercase["total"] == 2
        connection = sqlite3.connect(sqlite_db)
        try:
            codes = connection.execute(
                "SELECT language_code FROM dictionaries WHERE lower(language_code) = 'bughotu'"
            ).fetchall()
        finally:
            connection.close()
        assert codes == [("bughotu",)]
