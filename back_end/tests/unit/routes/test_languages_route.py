# tests/unit/routes/test_languages_route.py
"""
HTTP-level tests for GET /api/languages.

The listing is derived from verse rows, so each test writes verses through the
PUT route for a fresh unique language code and looks the language up by code
(the shared database also holds real languages).
"""

import uuid

import pytest
from httpx import AsyncClient


@pytest.fixture
def clean_test_language() -> str:
    """A unique test language code. The temp database is discarded with the test."""
    return f"test_lang_{uuid.uuid4().hex[:8]}"


def _find(payload: dict, code: str) -> dict:
    return next(entry for entry in payload["languages"] if entry["language_code"] == code)


class TestLanguagesListing:
    @pytest.mark.asyncio
    async def test_counts_percentages_and_flags(
        self, sqlite_client: AsyncClient, clean_test_language: str
    ):
        base = f"/api/verses/{clean_test_language}"
        for url, text in (
            (f"{base}/genesis/1/1", "In the beginning"),
            (f"{base}/genesis/1/2", ""),  # cleared: stored but not verified
            (f"{base}/matthew/1/1", "The book of the genealogy"),
        ):
            response = await sqlite_client.put(url, json={"translated_text": text})
            assert response.status_code == 200, response.text

        response = await sqlite_client.get("/api/languages")
        assert response.status_code == 200, response.text
        payload = response.json()
        entry = _find(payload, clean_test_language)

        assert entry["total_verses"] == 3
        assert entry["verified_count"] == 2
        assert entry["verification_progress"]["old_testament"] == 50.0
        assert entry["verification_progress"]["new_testament"] == 100.0
        assert entry["verification_progress"]["total"] == pytest.approx(200 / 3)
        assert entry["language_name"] == clean_test_language
        assert entry["status"] == "active"
        assert entry["is_base_language"] is False
        assert payload["count"] == len(payload["languages"])

    @pytest.mark.asyncio
    async def test_list_is_sorted_by_name(
        self, sqlite_client: AsyncClient, clean_test_language: str
    ):
        response = await sqlite_client.put(
            f"/api/verses/{clean_test_language}/genesis/1/1", json={"translated_text": "x"}
        )
        assert response.status_code == 200, response.text

        names = [
            entry["language_name"]
            for entry in (await sqlite_client.get("/api/languages")).json()["languages"]
        ]
        assert names == sorted(names)
