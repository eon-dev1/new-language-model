# tests/unit/routes/test_verse_routes.py
"""HTTP-level tests for verse verification (PATCH) and verse search (GET)."""

import uuid

import pytest
from httpx import AsyncClient


@pytest.fixture
def clean_test_language() -> str:
    """A unique test language code. The temp database is discarded with the test."""
    return f"test_lang_{uuid.uuid4().hex[:8]}"


async def _put(client: AsyncClient, code: str, book: str, chapter: int, verse: int, text: str):
    response = await client.put(
        f"/api/verses/{code}/{book}/{chapter}/{verse}", json={"translated_text": text}
    )
    assert response.status_code == 200, response.text


class TestVerify:
    @pytest.mark.asyncio
    async def test_verify_round_trips_through_get(
        self, sqlite_client: AsyncClient, clean_test_language: str
    ):
        await _put(sqlite_client, clean_test_language, "genesis", 1, 1, "some text")
        base = f"/api/verses/{clean_test_language}/genesis/1"

        for flag in (False, True, False):
            patched = await sqlite_client.patch(f"{base}/1/verify", json={"human_verified": flag})
            assert patched.status_code == 200, patched.text
            assert patched.json()["human_verified"] is flag
            verse = (await sqlite_client.get(base)).json()["verses"][0]
            assert verse["human_verified"] is flag

    @pytest.mark.asyncio
    async def test_unknown_verse_is_404(self, sqlite_client: AsyncClient, clean_test_language: str):
        response = await sqlite_client.patch(
            f"/api/verses/{clean_test_language}/genesis/1/1/verify", json={"human_verified": True}
        )
        assert response.status_code == 404


class TestSearch:
    @pytest.mark.asyncio
    async def test_finds_text_case_insensitively(
        self, sqlite_client: AsyncClient, clean_test_language: str
    ):
        await _put(sqlite_client, clean_test_language, "genesis", 1, 1, "Qzxwv Marker text")

        response = await sqlite_client.get(
            f"/api/verses/{clean_test_language}/search", params={"q": "qZXWV marker"}
        )
        assert response.status_code == 200, response.text
        results = response.json()["results"]
        assert [(r["book_code"], r["chapter"], r["verse"]) for r in results] == [("genesis", 1, 1)]
        assert results[0]["translated_text"] == "Qzxwv Marker text"

    @pytest.mark.asyncio
    async def test_no_match_and_metacharacters_are_200_and_empty(
        self, sqlite_client: AsyncClient, clean_test_language: str
    ):
        await _put(sqlite_client, clean_test_language, "genesis", 1, 1, "plain text")
        for query in ("zzzqqq no such", "[x"):
            response = await sqlite_client.get(
                f"/api/verses/{clean_test_language}/search", params={"q": query}
            )
            assert response.status_code == 200, response.text
            assert response.json()["results"] == []
            assert response.json()["count"] == 0

    @pytest.mark.asyncio
    async def test_limit_cuts_the_merged_list(
        self, sqlite_client: AsyncClient, clean_test_language: str
    ):
        for verse in range(1, 5):
            await _put(sqlite_client, clean_test_language, "genesis", 1, verse, f"Uvbnm {verse}")

        response = await sqlite_client.get(
            f"/api/verses/{clean_test_language}/search", params={"q": "uvbnm", "limit": 3}
        )
        body = response.json()
        assert body["count"] == 3
        assert [r["verse"] for r in body["results"]] == [1, 2, 3]
