"""
Tests for mcp_server/tools/dictionary.py - Dictionary tools.

Run with: pytest tests/unit/mcp_server/test_dictionary.py -v

The tools read and write SQLite; ``mock_mcp_db`` seeds ``TEST_DICTIONARIES``
(conftest.py) into the test's file, and stored rows are read back with
``_stored_entry``.
"""

import json
import sqlite3
import unicodedata

import pytest


def _stored_entry(db_path, language_code: str, word: str) -> dict | None:
    """The stored entry row for ``word``, decoded, or None."""
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    try:
        row = connection.execute(
            "SELECT e.* FROM entries e JOIN dictionaries d ON d.id = e.dictionary_id "
            "WHERE d.language_code = ? AND e.word = ?",
            (language_code, word),
        ).fetchone()
    finally:
        connection.close()
    if row is None:
        return None
    return {**dict(row), "examples": json.loads(row["examples"])}


class TestListDictionaryEntries:
    """Tests for list_dictionary_entries tool"""

    @pytest.mark.asyncio
    async def test_list_dictionary_entries_returns_entries(self, mock_mcp_db):
        """Returns entries for a language"""
        from mcp_server.tools.dictionary import list_dictionary_entries

        result = await list_dictionary_entries("heb")

        assert "entries" in result
        assert "total" in result
        assert result["total"] >= 1

    @pytest.mark.asyncio
    async def test_list_dictionary_entries_response_shape(self, mock_mcp_db):
        """Each entry has expected fields"""
        from mcp_server.tools.dictionary import list_dictionary_entries

        result = await list_dictionary_entries("heb")

        for entry in result["entries"]:
            assert "word" in entry
            assert "definition" in entry
            assert "part_of_speech" in entry

    @pytest.mark.asyncio
    async def test_list_dictionary_entries_returns_entries_for_language(self, mock_mcp_db):
        """Returns entries for the language"""
        from mcp_server.tools.dictionary import list_dictionary_entries

        result = await list_dictionary_entries("heb")

        assert "entries" in result

    @pytest.mark.asyncio
    async def test_list_dictionary_entries_pagination(self, mock_mcp_db):
        """Supports offset and limit for pagination"""
        from mcp_server.tools.dictionary import list_dictionary_entries

        # Get all entries
        await list_dictionary_entries("heb")

        # Get with limit
        limited = await list_dictionary_entries("heb", limit=1)

        assert len(limited["entries"]) <= 1
        assert limited["offset"] == 0
        assert limited["limit"] == 1

    @pytest.mark.asyncio
    async def test_list_dictionary_entries_offset(self, mock_mcp_db):
        """Offset skips entries"""
        from mcp_server.tools.dictionary import list_dictionary_entries

        first = await list_dictionary_entries("heb", offset=0, limit=1)
        second = await list_dictionary_entries("heb", offset=1, limit=1)

        if first["entries"] and second["entries"]:
            assert first["entries"][0]["word"] != second["entries"][0]["word"]

    @pytest.mark.asyncio
    async def test_list_dictionary_entries_language_not_found(self, mock_mcp_db):
        """Returns error for nonexistent language"""
        from mcp_server.tools.dictionary import list_dictionary_entries

        result = await list_dictionary_entries("nonexistent")

        assert "error" in result
        assert result["error"]["code"] == "not_found"

    @pytest.mark.asyncio
    async def test_list_dictionary_entries_empty_dictionary(self, mock_mcp_db):
        """Returns empty list for language with no entries"""
        from mcp_server.tools.dictionary import list_dictionary_entries

        # English exists but has no dictionary in test data
        result = await list_dictionary_entries("english")

        assert result["entries"] == []
        assert result["total"] == 0

    @pytest.mark.asyncio
    async def test_list_dictionary_entries_with_search(self, mock_mcp_db):
        """Filters entries by search term"""
        from mcp_server.tools.dictionary import list_dictionary_entries

        result = await list_dictionary_entries("heb", search="beginning")

        # Should find entry with "beginning" in definition
        if result["entries"]:
            assert any("beginning" in e["definition"].lower() for e in result["entries"])


class TestGetDictionaryEntry:
    """Tests for get_dictionary_entry tool"""

    @pytest.mark.asyncio
    async def test_get_dictionary_entry_exists(self, mock_mcp_db):
        """Returns entry when word exists"""
        from mcp_server.tools.dictionary import get_dictionary_entry

        result = await get_dictionary_entry("heb", "בראשית")

        assert "word" in result
        assert result["word"] == "בראשית"
        assert "definition" in result

    @pytest.mark.asyncio
    async def test_get_dictionary_entry_not_found(self, mock_mcp_db):
        """Returns error when word doesn't exist"""
        from mcp_server.tools.dictionary import get_dictionary_entry

        result = await get_dictionary_entry("heb", "nonexistent_word")

        assert "error" in result
        assert result["error"]["code"] == "not_found"

    @pytest.mark.asyncio
    async def test_get_dictionary_entry_returns_word_field(self, mock_mcp_db):
        """Entry returned has word field"""
        from mcp_server.tools.dictionary import get_dictionary_entry

        result = await get_dictionary_entry("heb", "בראשית")

        assert "word" in result

    @pytest.mark.asyncio
    async def test_get_dictionary_entry_language_not_found(self, mock_mcp_db):
        """Returns error for nonexistent language"""
        from mcp_server.tools.dictionary import get_dictionary_entry

        result = await get_dictionary_entry("nonexistent", "word")

        assert "error" in result
        assert result["error"]["code"] == "not_found"

    @pytest.mark.asyncio
    async def test_get_dictionary_entry_includes_examples(self, mock_mcp_db):
        """Entry includes examples field"""
        from mcp_server.tools.dictionary import get_dictionary_entry

        result = await get_dictionary_entry("heb", "בראשית")

        assert "examples" in result


class TestUpsertDictionaryEntries:
    """Tests for upsert_dictionary_entries tool"""

    @pytest.mark.asyncio
    async def test_upsert_dictionary_entries_insert_new(self, mock_mcp_db):
        """Inserts new entries"""
        from mcp_server.tools.dictionary import upsert_dictionary_entries

        new_entries = [
            {
                "word": "חדש",
                "definition": "new",
                "part_of_speech": "adjective",
            }
        ]

        result = await upsert_dictionary_entries("heb", new_entries)

        assert result["created"] >= 1
        assert "total" in result

    @pytest.mark.asyncio
    async def test_upsert_dictionary_entries_update_existing(self, mock_mcp_db):
        """Updates existing entries"""
        from mcp_server.tools.dictionary import upsert_dictionary_entries

        # Update existing word with new definition
        entries = [
            {
                "word": "בראשית",
                "definition": "In the very beginning",
                "part_of_speech": "noun",
            }
        ]

        result = await upsert_dictionary_entries("heb", entries)

        assert result["updated"] >= 1

    @pytest.mark.asyncio
    async def test_upsert_dictionary_entries_mixed(self, mock_mcp_db):
        """Handles mix of inserts and updates"""
        from mcp_server.tools.dictionary import upsert_dictionary_entries

        entries = [
            {"word": "בראשית", "definition": "Updated def", "part_of_speech": "noun"},
            {"word": "חדש", "definition": "new word", "part_of_speech": "adjective"},
        ]

        result = await upsert_dictionary_entries("heb", entries)

        assert result["created"] + result["updated"] == 2

    @pytest.mark.asyncio
    async def test_upsert_dictionary_entries_returns_counts(self, mock_mcp_db):
        """Returns created/updated/total counts"""
        from mcp_server.tools.dictionary import upsert_dictionary_entries

        entries = [{"word": "test", "definition": "test def", "part_of_speech": "noun"}]

        result = await upsert_dictionary_entries("heb", entries)

        assert "created" in result
        assert "updated" in result
        assert "total" in result

    @pytest.mark.asyncio
    async def test_upsert_dictionary_entries_empty_array(self, mock_mcp_db):
        """Handles empty entries array"""
        from mcp_server.tools.dictionary import upsert_dictionary_entries

        result = await upsert_dictionary_entries("heb", [])

        assert result["created"] == 0
        assert result["updated"] == 0

    @pytest.mark.asyncio
    async def test_upsert_dictionary_entries_language_not_found(self, mock_mcp_db):
        """Returns error for nonexistent language"""
        from mcp_server.tools.dictionary import upsert_dictionary_entries

        entries = [{"word": "test", "definition": "test", "part_of_speech": "noun"}]

        result = await upsert_dictionary_entries("nonexistent", entries)

        assert "error" in result
        assert result["error"]["code"] == "not_found"

    @pytest.mark.asyncio
    async def test_upsert_dictionary_entries_validates_entries(self, mock_mcp_db):
        """Validates entry structure"""
        from mcp_server.tools.dictionary import upsert_dictionary_entries

        # Missing required field 'definition'
        entries = [{"word": "test", "part_of_speech": "noun"}]

        result = await upsert_dictionary_entries("heb", entries)

        assert "error" in result
        assert result["error"]["code"] == "validation_error"

    @pytest.mark.asyncio
    async def test_upsert_rejects_oversized_word(self, mock_mcp_db):
        """Words exceeding max_length are rejected, not written."""
        from mcp_server.tools.dictionary import upsert_dictionary_entries

        entries = [{"word": "x" * 300, "definition": "test"}]
        result = await upsert_dictionary_entries("heb", entries)
        assert "error" in result or result.get("failed", 0) > 0

    @pytest.mark.asyncio
    async def test_upsert_rejects_wrong_type_definition(self, mock_mcp_db):
        """Definition must be a string, not a number or dict."""
        from mcp_server.tools.dictionary import upsert_dictionary_entries

        entries = [{"word": "test", "definition": 12345}]
        result = await upsert_dictionary_entries("heb", entries)
        assert "error" in result or result.get("failed", 0) > 0

    @pytest.mark.asyncio
    async def test_upsert_rejects_dollar_prefix_keys(self, mock_mcp_db):
        """Entries with $-prefixed keys (operator injection attempt) are rejected."""
        from mcp_server.tools.dictionary import upsert_dictionary_entries

        entries = [{"word": "test", "definition": "ok", "$set": {"x": 1}}]
        result = await upsert_dictionary_entries("heb", entries)
        assert "error" in result or result.get("failed", 0) > 0

    @pytest.mark.asyncio
    async def test_upsert_still_accepts_valid_entry(self, mock_mcp_db):
        """Regression: normal LLM-shaped entries still accepted after validation."""
        from mcp_server.tools.dictionary import upsert_dictionary_entries

        entries = [
            {
                "word": "shalom",
                "definition": "peace",
                "part_of_speech": "noun",
                "examples": ["shalom aleichem"],
            }
        ]
        result = await upsert_dictionary_entries("heb", entries)
        assert result.get("created", 0) + result.get("updated", 0) >= 1

    @pytest.mark.asyncio
    async def test_upsert_sets_human_verified_on_new_dictionary(self, mock_mcp_db, sqlite_db):
        """Regression: entries in a brand-new dictionary come out human_verified —
        this tool is only reachable via the chat approval flow, so a write reaching
        persistence has already been human-reviewed."""
        from mcp_server.tools.dictionary import upsert_dictionary_entries

        # "english" is a valid language with no dictionary yet (see
        # TEST_DICTIONARIES in conftest.py), so the dictionary row is created too.
        entries = [{"word": "new", "definition": "not old", "part_of_speech": "adjective"}]
        await upsert_dictionary_entries("english", entries)

        assert _stored_entry(sqlite_db, "english", "new")["human_verified"] == 1

    @pytest.mark.asyncio
    async def test_upsert_sets_human_verified_on_new_entry(self, mock_mcp_db, sqlite_db):
        """Regression: a new word added to an existing dictionary comes out
        human_verified."""
        from mcp_server.tools.dictionary import upsert_dictionary_entries

        entries = [{"word": "newword", "definition": "brand new", "part_of_speech": "noun"}]
        await upsert_dictionary_entries("heb", entries)

        assert _stored_entry(sqlite_db, "heb", "newword")["human_verified"] == 1

    @pytest.mark.asyncio
    async def test_upsert_flips_human_verified_on_existing_unverified_entry(
        self, mock_mcp_db, sqlite_db
    ):
        """Direct regression test for the reported bug: an AI-suggested correction to
        an entry that's currently human_verified=False (see 'אלהים' in
        TEST_DICTIONARIES, conftest.py) must come out verified once a human approves
        the tool call that saves it, matching routes/dictionary.py's REST behavior."""
        from mcp_server.tools.dictionary import upsert_dictionary_entries

        entries = [
            {
                "word": "אלהים",
                "definition": "corrected: God, gods (plural form)",
                "part_of_speech": "noun",
            }
        ]
        result = await upsert_dictionary_entries("heb", entries)
        assert result["updated"] == 1

        stored = _stored_entry(sqlite_db, "heb", "אלהים")
        assert stored["human_verified"] == 1
        assert stored["definition"] == "corrected: God, gods (plural form)"

    @pytest.mark.asyncio
    async def test_upsert_rejects_client_supplied_human_verified(self, mock_mcp_db):
        """Contract lock: human_verified is never client-settable, only server-forced.
        CreateEntryRequest has extra='forbid' and no human_verified field, so an entry
        payload trying to set it (e.g. a misbehaving LLM claiming its own entry is
        verified) is rejected outright rather than silently accepted or overridden."""
        from mcp_server.tools.dictionary import upsert_dictionary_entries

        entries = [{"word": "test", "definition": "def", "human_verified": True}]
        result = await upsert_dictionary_entries("heb", entries)

        assert "error" in result
        assert result["error"]["code"] == "validation_error"

    @pytest.mark.asyncio
    async def test_upsert_duplicate_word_in_batch_does_not_crash(self, mock_mcp_db, sqlite_db):
        """Regression: a batch that repeats the same new word twice used to raise
        IndexError. The second occurrence took the update ($set) branch against an
        index that only exists after the first occurrence's $push executes, but the
        code indexed into the pre-loop entries snapshot, which doesn't have it yet.
        The second occurrence should win and merge cleanly, not crash."""
        from mcp_server.tools.dictionary import upsert_dictionary_entries

        entries = [
            {"word": "dup_test", "definition": "first def", "part_of_speech": "noun"},
            {"word": "dup_test", "definition": "corrected def", "part_of_speech": "noun"},
        ]
        result = await upsert_dictionary_entries("heb", entries)

        assert "error" not in result
        assert result["created"] == 1
        assert result["updated"] == 1

        stored = _stored_entry(sqlite_db, "heb", "dup_test")
        assert stored["definition"] == "corrected def"
        assert stored["human_verified"] == 1


# Stored text and a search term that fold_for_search matches but lower() does
# not (same probes as test_memories_tools.py).
_FOLD_PROBES = [
    pytest.param("ΑΣ", "ασ", id="final-sigma"),
    pytest.param("Straße", "strasse", id="sharp-s"),
    pytest.param(
        unicodedata.normalize("NFC", "École"),
        unicodedata.normalize("NFD", "école"),
        id="nfd-term",
    ),
]


class TestSqliteStorageContracts:
    """Upsert merge, word normalization, search folding and paging on SQLite."""

    @pytest.mark.asyncio
    async def test_update_keeps_created_at_and_omitted_fields(self, mock_mcp_db, sqlite_db):
        from mcp_server.tools.dictionary import upsert_dictionary_entries

        before = _stored_entry(sqlite_db, "heb", "בראשית")
        result = await upsert_dictionary_entries(
            "heb", [{"word": "בראשית", "definition": "In the very beginning"}]
        )
        assert result["updated"] == 1

        after = _stored_entry(sqlite_db, "heb", "בראשית")
        assert after["definition"] == "In the very beginning"
        assert after["part_of_speech"] == before["part_of_speech"] == "noun"
        assert after["examples"] == before["examples"] == ["Genesis 1:1"]
        assert after["created_at"] == before["created_at"] == "2024-01-01T00:00:00.000000+00:00"
        assert after["updated_at"] is not None

    @pytest.mark.asyncio
    async def test_insert_sets_omitted_fields(self, mock_mcp_db, sqlite_db):
        from mcp_server.tools.dictionary import upsert_dictionary_entries

        await upsert_dictionary_entries("heb", [{"word": "bare", "definition": "d"}])

        stored = _stored_entry(sqlite_db, "heb", "bare")
        assert stored["part_of_speech"] is None
        assert stored["examples"] == []
        assert stored["created_at"] is not None
        assert stored["created_at"] == stored["updated_at"]

    @pytest.mark.asyncio
    async def test_word_is_normalized(self, mock_mcp_db, sqlite_db):
        from mcp_server.tools.dictionary import upsert_dictionary_entries

        first = await upsert_dictionary_entries("heb", [{"word": " Tok ", "definition": "first"}])
        second = await upsert_dictionary_entries("heb", [{"word": "TOK", "definition": "second"}])

        assert (first["created"], second["created"], second["updated"]) == (1, 0, 1)
        assert second["total"] == first["total"]
        assert _stored_entry(sqlite_db, "heb", "tok")["definition"] == "second"

    @pytest.mark.asyncio
    async def test_new_dictionary_row_is_complete(self, mock_mcp_db, sqlite_db):
        from mcp_server.tools.dictionary import upsert_dictionary_entries

        await upsert_dictionary_entries("english", [{"word": "a", "definition": "d"}])

        connection = sqlite3.connect(sqlite_db)
        try:
            row = connection.execute(
                "SELECT language_name, dictionary_name, categories, metadata, created_at "
                "FROM dictionaries WHERE language_code = 'english'"
            ).fetchone()
        finally:
            connection.close()
        assert row[:2] == ("English", "English Dictionary")
        assert json.loads(row[2]) == ["noun", "verb", "adjective", "adverb", "other"]
        assert json.loads(row[3])["description"] == "Dictionary for english"
        assert row[4] is not None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("requested", ["SHALOM", "  shalom  ", "Shalom"])
    async def test_get_entry_ignores_case_and_padding(self, mock_mcp_db, requested):
        from mcp_server.tools.dictionary import get_dictionary_entry, upsert_dictionary_entries

        await upsert_dictionary_entries("heb", [{"word": "shalom", "definition": "peace"}])

        result = await get_dictionary_entry("heb", requested)

        assert result["word"] == "shalom"
        assert result["definition"] == "peace"

    @pytest.mark.asyncio
    async def test_entry_shape_has_decoded_types(self, mock_mcp_db):
        from mcp_server.tools.dictionary import get_dictionary_entry

        result = await get_dictionary_entry("heb", "בראשית")

        assert result["examples"] == ["Genesis 1:1"]
        assert result["human_verified"] is True
        assert result["created_at"] == "2024-01-01T00:00:00.000000+00:00"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("stored", "term"), _FOLD_PROBES)
    async def test_search_folds_word_and_definition(self, mock_mcp_db, stored, term):
        from mcp_server.tools.dictionary import list_dictionary_entries, upsert_dictionary_entries

        await upsert_dictionary_entries(
            "heb",
            [
                {"word": stored, "definition": "matched by word"},
                {"word": "other", "definition": f"mentions {stored} here"},
            ],
        )

        result = await list_dictionary_entries("heb", search=term)

        assert sorted(e["definition"] for e in result["entries"]) == [
            "matched by word",
            f"mentions {stored} here",
        ]
        assert result["total"] == 2

    @pytest.mark.asyncio
    async def test_list_is_alphabetical_and_pages_do_not_overlap(self, mock_mcp_db):
        from mcp_server.tools.dictionary import list_dictionary_entries, upsert_dictionary_entries

        await upsert_dictionary_entries(
            "heb",
            [{"word": word, "definition": "d"} for word in ["delta", "alpha", "charlie", "bravo"]],
        )

        everything = await list_dictionary_entries("heb")
        words = [e["word"] for e in everything["entries"]]
        assert words == sorted(words)
        assert everything["total"] == 6  # two seeded Hebrew words plus four

        first = await list_dictionary_entries("heb", offset=0, limit=3)
        second = await list_dictionary_entries("heb", offset=3, limit=3)
        paged = [e["word"] for e in first["entries"] + second["entries"]]
        assert paged == words
