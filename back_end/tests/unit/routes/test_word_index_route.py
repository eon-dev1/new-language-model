# tests/unit/routes/test_word_index_route.py
"""
Black-box tests of POST /api/word-index/rebuild.

The ``client`` and ``lang`` fixtures below are the only database-specific code.
"""

import uuid

import pytest
import pytest_asyncio
from httpx import AsyncClient

from db_connector.sqlite_connection import run_db
from db_connector.sqlite_schema import seed_required_data
from tests.helpers import seed_sqlite_bible_texts, seed_sqlite_languages


@pytest_asyncio.fixture
async def client(sqlite_client: AsyncClient) -> AsyncClient:
    return sqlite_client


@pytest.fixture
def lang() -> str:
    """A unique test language code. The temp database is discarded with the test."""
    return f"test_lang_{uuid.uuid4().hex[:8]}"


@pytest_asyncio.fixture
async def english(sqlite_db) -> str:
    """The base language's code, after seeding its row (sqlite_db starts empty)."""
    await run_db(seed_required_data, write=True)
    return "english"


class TestRebuildRefusals:
    @pytest.mark.asyncio
    async def test_unknown_language_is_404(self, client, lang):
        response = await client.post("/api/word-index/rebuild", json={"language_code": lang})
        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_base_language_is_400(self, client, english):
        response = await client.post("/api/word-index/rebuild", json={"language_code": english})
        assert response.status_code == 400


class TestRebuildSuccess:
    @pytest.mark.asyncio
    async def test_rebuild_returns_counts(self, client, lang, sqlite_db):
        seed_sqlite_languages(sqlite_db, [{"language_code": lang, "is_base_language": False}])
        seed_sqlite_bible_texts(
            sqlite_db,
            [
                {
                    "language_code": lang,
                    "book_code": "genesis",
                    "chapter": 1,
                    "verse": verse,
                    "translated_text": text,
                }
                for verse, text in [(1, "Na God ke taram"), (2, "na rarangai")]
            ],
        )

        response = await client.post("/api/word-index/rebuild", json={"language_code": lang})

        assert response.status_code == 200, response.text
        data = response.json()
        assert data["success"] is True
        assert data["language_code"] == lang
        assert data["words_indexed"] == 5
        assert data["verses_processed"] == 2
        assert isinstance(data["duration_ms"], int)
