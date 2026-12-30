# tests/unit/routes/test_dictionary_delete.py
"""
Tests for dictionary entry deletion (POST /api/dictionary/{language}/entries/delete).

Run against a fresh SQLite file per test (``sqlite_client``). Stored entry rows
are read directly through ``run_db`` where the HTTP response alone cannot show
what was removed.
"""

import asyncio
import uuid

import pytest
from httpx import AsyncClient

from db_connector.sqlite_connection import run_db


@pytest.fixture
def clean_test_language() -> str:
    """A unique test language code. The temp database is discarded with the test."""
    return f"test_lang_{uuid.uuid4().hex[:8]}"


async def _create_entry(client: AsyncClient, language: str, word: str) -> None:
    response = await client.post(
        f"/api/dictionary/{language}/entries",
        json={"word": word, "definition": f"definition of {word}", "examples": []},
    )
    assert response.status_code == 200, f"Failed to seed '{word}': {response.text}"


async def _stored_words(language: str) -> list[str]:
    """The words stored for ``language``, read from the entries table."""
    rows = await run_db(
        lambda conn: conn.execute(
            "SELECT e.word FROM entries e JOIN dictionaries d ON d.id = e.dictionary_id "
            "WHERE d.language_code = ? ORDER BY e.word",
            (language,),
        ).fetchall()
    )
    return [word for (word,) in rows]


class TestDictionaryDeleteBasic:
    @pytest.mark.asyncio
    async def test_single_delete(self, sqlite_client, clean_test_language):
        await _create_entry(sqlite_client, clean_test_language, "alpha")

        response = await sqlite_client.post(
            f"/api/dictionary/{clean_test_language}/entries/delete",
            json={"words": ["alpha"]},
        )
        assert response.status_code == 200
        assert response.json()["absent"] == ["alpha"]

        get_response = await sqlite_client.get(f"/api/dictionary/{clean_test_language}/entries")
        assert get_response.json()["count"] == 0

    @pytest.mark.asyncio
    async def test_bulk_delete(self, sqlite_client, clean_test_language):
        for word in ["alpha", "beta", "gamma"]:
            await _create_entry(sqlite_client, clean_test_language, word)

        response = await sqlite_client.post(
            f"/api/dictionary/{clean_test_language}/entries/delete",
            json={"words": ["alpha", "beta"]},
        )
        assert response.status_code == 200
        assert set(response.json()["absent"]) == {"alpha", "beta"}

        get_response = await sqlite_client.get(f"/api/dictionary/{clean_test_language}/entries")
        remaining = [e["word"] for e in get_response.json()["entries"]]
        assert remaining == ["gamma"]

    @pytest.mark.asyncio
    async def test_partial_not_found_checks_ground_truth(self, sqlite_client, clean_test_language):
        await _create_entry(sqlite_client, clean_test_language, "alpha")

        response = await sqlite_client.post(
            f"/api/dictionary/{clean_test_language}/entries/delete",
            json={"words": ["alpha", "nonexistent"]},
        )
        assert response.status_code == 200
        # Response does not distinguish found vs not-found — both are "absent".
        assert set(response.json()["absent"]) == {"alpha", "nonexistent"}

        # Ground truth: only the real word was actually removed.
        assert await _stored_words(clean_test_language) == []

    @pytest.mark.asyncio
    async def test_all_not_found_returns_200_not_500(self, sqlite_client, clean_test_language):
        await _create_entry(sqlite_client, clean_test_language, "alpha")

        response = await sqlite_client.post(
            f"/api/dictionary/{clean_test_language}/entries/delete",
            json={"words": ["nonexistent1", "nonexistent2"]},
        )
        assert response.status_code == 200
        assert set(response.json()["absent"]) == {"nonexistent1", "nonexistent2"}

        get_response = await sqlite_client.get(f"/api/dictionary/{clean_test_language}/entries")
        assert get_response.json()["count"] == 1

    @pytest.mark.asyncio
    async def test_404_for_missing_language(self, sqlite_client, clean_test_language):
        response = await sqlite_client.post(
            f"/api/dictionary/{clean_test_language}/entries/delete",
            json={"words": ["alpha"]},
        )
        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_concurrent_duplicate_requests_both_succeed(
        self, sqlite_client, clean_test_language
    ):
        await _create_entry(sqlite_client, clean_test_language, "alpha")
        await _create_entry(sqlite_client, clean_test_language, "beta")

        results = await asyncio.gather(
            sqlite_client.post(
                f"/api/dictionary/{clean_test_language}/entries/delete", json={"words": ["alpha"]}
            ),
            sqlite_client.post(
                f"/api/dictionary/{clean_test_language}/entries/delete", json={"words": ["alpha"]}
            ),
        )
        for response in results:
            assert response.status_code == 200

        assert await _stored_words(clean_test_language) == ["beta"]

    @pytest.mark.asyncio
    async def test_more_words_than_sqlite_bound_variable_limit(
        self, sqlite_client, clean_test_language
    ):
        """
        The request has no maximum length. 40,000 words is above SQLite's
        limit of 32,766 bound variables, so binding one placeholder per word
        would fail with "too many SQL variables".
        """
        await _create_entry(sqlite_client, clean_test_language, "alpha")
        await _create_entry(sqlite_client, clean_test_language, "keep")
        words = ["alpha"] + [f"word{i}" for i in range(39_999)]

        response = await sqlite_client.post(
            f"/api/dictionary/{clean_test_language}/entries/delete", json={"words": words}
        )

        assert response.status_code == 200, response.text
        assert len(response.json()["absent"]) == 40_000
        assert await _stored_words(clean_test_language) == ["keep"]


class TestDictionaryDeleteNormalization:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("request_word", ["ALPHA", "  alpha  ", "Alpha"])
    async def test_differently_cased_or_padded_request_word_deletes_it(
        self, sqlite_client, clean_test_language, request_word
    ):
        await _create_entry(sqlite_client, clean_test_language, "alpha")

        response = await sqlite_client.post(
            f"/api/dictionary/{clean_test_language}/entries/delete",
            json={"words": [request_word]},
        )
        assert response.status_code == 200
        assert response.json()["absent"] == ["alpha"]
        assert await _stored_words(clean_test_language) == []

    @pytest.mark.asyncio
    async def test_delete_is_scoped_to_its_dictionary(self, sqlite_client, clean_test_language):
        other_language = f"test_lang_{uuid.uuid4().hex[:8]}"
        await _create_entry(sqlite_client, clean_test_language, "alpha")
        await _create_entry(sqlite_client, other_language, "alpha")

        response = await sqlite_client.post(
            f"/api/dictionary/{clean_test_language}/entries/delete",
            json={"words": ["alpha"]},
        )
        assert response.status_code == 200

        assert await _stored_words(clean_test_language) == []
        assert await _stored_words(other_language) == ["alpha"]
