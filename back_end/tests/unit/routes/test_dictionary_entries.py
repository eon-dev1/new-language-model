# tests/unit/routes/test_dictionary_entries.py
"""
Black-box tests of the dictionary entry routes (GET, POST, PATCH verify, POST delete).

They talk to the API over HTTP only, so they pin the observable contract
independently of how entries are stored. Every class except the last uses
only the ``client``, ``lang`` and ``other_lang`` fixtures; the last one also
reads stored rows through ``run_db``.
"""

import asyncio
import json
import uuid

import pytest
import pytest_asyncio
from httpx import AsyncClient

from db_connector.sqlite_connection import run_db
from tests.helpers import as_utc


@pytest_asyncio.fixture
async def client(sqlite_client: AsyncClient) -> AsyncClient:
    return sqlite_client


@pytest.fixture
def lang() -> str:
    """A unique test language code. The temp database is discarded with the test."""
    return f"test_lang_{uuid.uuid4().hex[:8]}"


@pytest.fixture
def other_lang() -> str:
    """A second unique language code, for tests that need two languages."""
    return f"test_lang_{uuid.uuid4().hex[:8]}"


async def _post(client: AsyncClient, lang: str, word: str, **fields):
    body = {"word": word, "definition": f"definition of {word}", "examples": [], **fields}
    return await client.post(f"/api/dictionary/{lang}/entries", json=body)


async def _entries(client: AsyncClient, lang: str) -> list[dict]:
    response = await client.get(f"/api/dictionary/{lang}/entries")
    assert response.status_code == 200, response.text
    return response.json()["entries"]


async def _entry(client: AsyncClient, lang: str, word: str) -> dict:
    matches = [e for e in await _entries(client, lang) if e["word"] == word]
    assert len(matches) == 1, f"expected one '{word}' entry, got {matches}"
    return matches[0]


class TestCreateAndUpdate:
    @pytest.mark.asyncio
    async def test_update_existing_word(self, client, lang):
        created = await _post(client, lang, "alpha", definition="first", examples=["one"])
        assert created.status_code == 200
        assert created.json()["action"] == "created"
        before = await _entry(client, lang, "alpha")

        updated = await _post(
            client, lang, "alpha", definition="second", examples=["two"], original_word="alpha"
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["action"] == "updated"

        after = await _entry(client, lang, "alpha")
        assert after["definition"] == "second"
        assert after["examples"] == ["two"]
        assert as_utc(after["created_at"]) == as_utc(before["created_at"])
        # >= rather than >: the clock may not advance between two fast requests.
        assert as_utc(after["updated_at"]) >= as_utc(before["updated_at"])

    @pytest.mark.asyncio
    async def test_identical_body_twice_both_succeed(self, client, lang):
        first = await _post(client, lang, "alpha", original_word="alpha")
        second = await _post(client, lang, "alpha", original_word="alpha")
        assert first.status_code == 200, first.text
        assert second.status_code == 200, second.text
        assert first.json()["action"] == "created"
        assert second.json()["action"] == "updated"

    @pytest.mark.asyncio
    async def test_existing_word_without_original_word_conflicts(self, client, lang):
        await _post(client, lang, "alpha", part_of_speech="noun")
        response = await _post(client, lang, "alpha")
        assert response.status_code == 409
        detail = response.json()["detail"]
        assert detail["error"] == "word_conflict"
        assert detail["word"] == "alpha"
        assert detail["existing_preview"] == {
            "part_of_speech": "noun",
            "definition": "definition of alpha",
        }

    @pytest.mark.asyncio
    async def test_original_word_equal_to_word_updates(self, client, lang):
        await _post(client, lang, "alpha")
        response = await _post(client, lang, "alpha", original_word="alpha")
        assert response.status_code == 200
        assert response.json()["action"] == "updated"

    @pytest.mark.asyncio
    async def test_rename_onto_existing_word_conflicts(self, client, lang):
        await _post(client, lang, "alpha")
        await _post(client, lang, "beta")
        response = await _post(client, lang, "beta", original_word="alpha")
        assert response.status_code == 409
        assert response.json()["detail"]["error"] == "word_conflict"

    @pytest.mark.asyncio
    async def test_rename_to_free_word_creates_and_keeps_original(self, client, lang):
        await _post(client, lang, "alpha")
        response = await _post(client, lang, "gamma", original_word="alpha")
        assert response.status_code == 200
        assert response.json()["action"] == "created"
        assert [e["word"] for e in await _entries(client, lang)] == ["alpha", "gamma"]


class TestWordForm:
    @pytest.mark.asyncio
    async def test_padded_mixed_case_word_is_stored_normalized(self, client, lang):
        response = await _post(client, lang, " Alpha ")
        assert response.status_code == 200
        assert response.json()["word"] == "alpha"
        assert [e["word"] for e in await _entries(client, lang)] == ["alpha"]

    @pytest.mark.asyncio
    async def test_differently_cased_word_conflicts(self, client, lang):
        await _post(client, lang, " Alpha ")
        response = await _post(client, lang, "ALPHA")
        assert response.status_code == 409


class TestVerify:
    @pytest.mark.asyncio
    async def test_verify_round_trip(self, client, lang):
        await _post(client, lang, "alpha")
        for value in (False, True):
            response = await client.patch(
                f"/api/dictionary/{lang}/entries/alpha/verify", json={"human_verified": value}
            )
            assert response.status_code == 200, response.text
            assert response.json()["human_verified"] is value
            assert (await _entry(client, lang, "alpha"))["human_verified"] is value

    @pytest.mark.asyncio
    async def test_unknown_word_is_404(self, client, lang):
        await _post(client, lang, "alpha")
        response = await client.patch(
            f"/api/dictionary/{lang}/entries/missing/verify", json={"human_verified": True}
        )
        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_unknown_language_is_404(self, client, lang):
        response = await client.patch(
            f"/api/dictionary/{lang}/entries/alpha/verify", json={"human_verified": True}
        )
        assert response.status_code == 404

    @pytest.mark.asyncio
    @pytest.mark.parametrize("url_word", ["ALPHA", " alpha "])
    async def test_cased_or_padded_url_word_finds_entry(self, client, lang, url_word):
        await _post(client, lang, "alpha")
        response = await client.patch(
            f"/api/dictionary/{lang}/entries/{url_word}/verify", json={"human_verified": False}
        )
        assert response.status_code == 200, response.text
        assert (await _entry(client, lang, "alpha"))["human_verified"] is False

    @pytest.mark.asyncio
    async def test_saving_an_unverified_entry_verifies_it(self, client, lang):
        await _post(client, lang, "alpha")
        await client.patch(
            f"/api/dictionary/{lang}/entries/alpha/verify", json={"human_verified": False}
        )
        response = await _post(client, lang, "alpha", original_word="alpha")
        assert response.status_code == 200
        assert (await _entry(client, lang, "alpha"))["human_verified"] is True


class TestListAndValidation:
    @pytest.mark.asyncio
    async def test_get_is_alphabetical(self, client, lang):
        for word in ["gamma", "alpha", "beta"]:
            await _post(client, lang, word)
        response = await client.get(f"/api/dictionary/{lang}/entries")
        data = response.json()
        assert [e["word"] for e in data["entries"]] == ["alpha", "beta", "gamma"]
        assert data["count"] == 3

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "body",
        [
            {"word": "alpha", "definition": ""},
            {"word": "alpha", "definition": "x", "unexpected": 1},
            {"word": "a" * 201, "definition": "x"},
        ],
        ids=["empty-definition", "extra-field", "over-long-word"],
    )
    async def test_invalid_body_is_422(self, client, lang, body):
        response = await client.post(f"/api/dictionary/{lang}/entries", json=body)
        assert response.status_code == 422


class TestDeleteScope:
    @pytest.mark.asyncio
    async def test_delete_is_scoped_to_its_language(self, client, lang, other_lang):
        await _post(client, lang, "alpha")
        await _post(client, other_lang, "alpha")

        response = await client.post(
            f"/api/dictionary/{lang}/entries/delete", json={"words": ["alpha"]}
        )
        assert response.status_code == 200

        assert await _entries(client, lang) == []
        assert [e["word"] for e in await _entries(client, other_lang)] == ["alpha"]


class TestSqliteOnlyContracts:
    """Behavior that is new with, or specific to, the SQLite storage."""

    @pytest.mark.asyncio
    async def test_blank_word_is_422(self, client, lang):
        response = await client.post(
            f"/api/dictionary/{lang}/entries", json={"word": "   ", "definition": "x"}
        )
        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_language_row_not_required(self, client, lang):
        has_language = await run_db(
            lambda conn: conn.execute(
                "SELECT 1 FROM languages WHERE language_code = ?", (lang,)
            ).fetchone()
        )
        assert has_language is None

        assert (await _post(client, lang, "alpha")).status_code == 200
        assert [e["word"] for e in await _entries(client, lang)] == ["alpha"]

    @pytest.mark.asyncio
    async def test_first_post_creates_named_dictionary(self, client):
        assert (await _post(client, "tok_pisin", "alpha")).status_code == 200

        row = await run_db(
            lambda conn: conn.execute(
                "SELECT language_name, dictionary_name, categories, metadata FROM dictionaries "
                "WHERE language_code = 'tok_pisin'"
            ).fetchone()
        )
        assert row[:2] == ("Tok Pisin", "Tok Pisin Dictionary")
        assert json.loads(row[2]) == ["noun", "verb", "adjective", "adverb", "other"]
        assert json.loads(row[3]) == {
            "description": "Dictionary for tok_pisin",
            "version": "1.0",
            "status": "active",
        }

    @pytest.mark.asyncio
    async def test_concurrent_creates_of_one_word_conflict(self, client, lang):
        """
        Two simultaneous creates of one new word: one succeeds, one gets 409,
        and one row is stored. Repeated because a single round could pass by
        thread scheduling if the existence check and the write were separate
        transactions.
        """
        for round_number in range(20):
            word = f"word{round_number}"
            responses = await asyncio.gather(_post(client, lang, word), _post(client, lang, word))
            assert sorted(r.status_code for r in responses) == [200, 409], word

        counts = await run_db(
            lambda conn: conn.execute(
                "SELECT e.word, COUNT(*) FROM entries e "
                "JOIN dictionaries d ON d.id = e.dictionary_id "
                "WHERE d.language_code = ? GROUP BY e.word",
                (lang,),
            ).fetchall()
        )
        assert dict(counts) == {f"word{i}": 1 for i in range(20)}
