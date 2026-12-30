"""
Tests for mcp_server/tools/language.py - Language tools.

TDD: These tests are written BEFORE the implementation.
Run with: pytest tests/unit/mcp_server/test_language.py -v
"""

import pytest

from db_connector.sqlite_connection import run_db


class TestListLanguages:
    """Tests for list_languages tool"""

    @pytest.mark.asyncio
    async def test_list_languages_returns_all(self, mock_mcp_db):
        """Returns all languages in database"""
        from mcp_server.tools.language import list_languages

        result = await list_languages()

        assert "languages" in result
        assert result["count"] == 3  # English, Hebrew, Bughotu
        assert len(result["languages"]) == 3

    @pytest.mark.asyncio
    async def test_list_languages_response_shape(self, mock_mcp_db):
        """Each language has expected fields"""
        from mcp_server.tools.language import list_languages

        result = await list_languages()

        for lang in result["languages"]:
            assert "code" in lang
            assert "name" in lang
            assert "status" in lang
            assert "is_base_language" in lang

    @pytest.mark.asyncio
    async def test_list_languages_includes_progress(self, mock_mcp_db):
        """Languages include translation stats"""
        from mcp_server.tools.language import list_languages

        result = await list_languages()

        # Find Hebrew
        heb = next(lang for lang in result["languages"] if lang["code"] == "heb")
        assert "translation_stats" in heb
        assert "books_started" in heb["translation_stats"]
        assert "verses_translated" in heb["translation_stats"]

    @pytest.mark.asyncio
    async def test_list_languages_empty_db(self, mock_mcp_db):
        """Returns empty list when no languages"""
        from mcp_server.tools.language import list_languages

        await run_db(lambda conn: conn.execute("DELETE FROM languages"), write=True)

        result = await list_languages()

        assert result["languages"] == []
        assert result["count"] == 0

    @pytest.mark.asyncio
    async def test_list_languages_is_ordered_by_code(self, mock_mcp_db):
        """The order is by language code, not insertion order"""
        from mcp_server.tools.language import list_languages

        result = await list_languages()

        codes = [lang["code"] for lang in result["languages"]]
        assert codes == sorted(codes)
        assert codes == ["bughotu", "english", "heb"]

    @pytest.mark.asyncio
    async def test_list_languages_english_has_translation_stats(self, mock_mcp_db):
        """English has translation stats"""
        from mcp_server.tools.language import list_languages

        result = await list_languages()

        english = next(lang for lang in result["languages"] if lang["code"] == "english")
        assert "translation_stats" in english
        assert "books_started" in english["translation_stats"]


class TestGetLanguageInfo:
    """Tests for get_language_info tool"""

    @pytest.mark.asyncio
    async def test_get_language_info_exists(self, mock_mcp_db):
        """Returns full language document when found"""
        from mcp_server.tools.language import get_language_info

        result = await get_language_info("english")

        assert result["language_code"] == "english"
        assert result["language_name"] == "English"
        assert result["is_base_language"] is True

    @pytest.mark.asyncio
    async def test_get_language_info_not_found(self, mock_mcp_db):
        """Returns error when language doesn't exist"""
        from mcp_server.tools.language import get_language_info

        result = await get_language_info("nonexistent")

        assert "error" in result
        assert result["error"]["code"] == "not_found"

    @pytest.mark.asyncio
    async def test_get_language_info_includes_translation_stats(self, mock_mcp_db):
        """Returns translation stats"""
        from mcp_server.tools.language import get_language_info

        result = await get_language_info("heb")

        assert "translation_stats" in result

    @pytest.mark.asyncio
    async def test_get_language_info_case_insensitive(self, mock_mcp_db):
        """Handles case variations in language code"""
        from mcp_server.tools.language import get_language_info

        result = await get_language_info("ENGLISH")

        assert result["language_code"] == "english"

    @pytest.mark.asyncio
    async def test_get_language_info_includes_metadata(self, mock_mcp_db):
        """Returns language metadata"""
        from mcp_server.tools.language import get_language_info

        result = await get_language_info("heb")

        assert "metadata" in result
