"""
Integration tests for the MCP tools working with English as the base language.

The tools run against a temporary SQLite file holding the required English row
and the bundled Genesis file.
"""

import pytest

from db_connector.sqlite_connection import run_db
from db_connector.sqlite_schema import seed_required_data
from routes.load_base_language import BUNDLED_ENGLISH_USFM
from utils.usfm_parser.usfm_importer import import_usfm_file

pytestmark = pytest.mark.integration


@pytest.fixture
async def english_genesis(sqlite_db):
    """A fresh SQLite file with the required English row and the bundled Genesis file imported."""
    await run_db(seed_required_data, write=True)
    (genesis_file,) = sorted(BUNDLED_ENGLISH_USFM.glob("*GEN*.usfm"))
    result = await import_usfm_file(genesis_file, "english", "English")
    assert result.verses_imported > 0, result.errors


@pytest.mark.usefixtures("english_genesis")
class TestEnglishMCPToolIntegration:
    """
    Tests for MCP tools working with English language.

    The tools read a fresh SQLite file that holds the required English row and
    the bundled Genesis file, imported with the importer.
    """

    @pytest.mark.asyncio
    async def test_validate_language_succeeds_for_english(self):
        """validate_language should succeed for English."""
        from mcp_server.tools.base import validate_language

        # Should not raise ToolError
        lang_doc = await validate_language("english")

        assert lang_doc is not None
        assert lang_doc["language_code"] == "english"
        assert lang_doc["is_base_language"] is True

    @pytest.mark.asyncio
    async def test_get_bible_chunk_returns_english_verses(self):
        """get_bible_chunk should return English verses from bible_texts."""
        from mcp_server.tools.bible import get_bible_chunk

        result = await get_bible_chunk("english", limit=5)

        # Should not be an error response
        assert "error" not in result, f"Got error: {result.get('error')}"

        # Should have verses
        assert "verses" in result
        assert len(result["verses"]) > 0, "Should return at least one verse"

        # Verify verse structure
        verse = result["verses"][0]
        assert "text" in verse
        assert "book_code" in verse
        assert len(verse["text"]) > 0, "Verse text should not be empty"

    @pytest.mark.asyncio
    async def test_get_chapter_returns_english_genesis_1(self):
        """get_chapter should return Genesis chapter 1 in English."""
        from mcp_server.tools.bible import get_chapter

        result = await get_chapter("english", "genesis", 1)

        assert "error" not in result, f"Got error: {result.get('error')}"
        assert "verses" in result
        assert result["count"] == 31, "Genesis 1 should have 31 verses"

        # First verse should be "In the beginning..."
        first_verse = result["verses"][0]
        assert first_verse["verse"] == 1
        assert "beginning" in first_verse["text"].lower()

    @pytest.mark.asyncio
    async def test_english_verses_have_no_human_verified_field(self):
        """English verses should not include human_verified field."""
        from mcp_server.tools.bible import get_chapter

        result = await get_chapter("english", "genesis", 1)

        assert "error" not in result
        for verse in result["verses"]:
            assert "human_verified" not in verse, "English verses should not have human_verified"
