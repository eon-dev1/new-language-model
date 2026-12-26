# tests/unit/routes/test_new_language_route.py
"""HTTP-level tests for POST /api/new-language on SQLite (English is never posted)."""

import asyncio
import json
import uuid
from unittest.mock import patch

import pytest
from httpx import AsyncClient

from db_connector.sqlite_connection import run_db


@pytest.fixture
def clean_test_language() -> str:
    return f"test_lang_{uuid.uuid4().hex[:8]}"


async def _row_counts(code: str) -> dict[str, int]:
    def count(conn):
        return {
            table: conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE language_code = ?",
                (code,),
            ).fetchone()[0]
            for table in ("languages", "bible_books", "dictionaries", "grammar_systems")
        }

    return await run_db(count)


class TestNewLanguage:
    @pytest.mark.asyncio
    async def test_create_then_repeat(self, sqlite_client: AsyncClient, clean_test_language: str):
        first = await sqlite_client.post(
            "/api/new-language", params={"language": clean_test_language}
        )
        assert first.status_code == 200, first.text
        body = first.json()
        assert body["language_code"] == clean_test_language
        assert body["is_base_language"] == "False"
        # language + 66 books + dictionary + grammar system
        assert body["documents_created"] == "69"
        assert json.loads(body["collections_touched"].replace("'", '"')) == [
            "languages",
            "bible_books",
            "dictionaries",
            "grammar_systems",
        ]

        second = await sqlite_client.post(
            "/api/new-language", params={"language": clean_test_language}
        )
        assert second.status_code == 200, second.text
        assert second.json()["documents_created"] == "0"
        assert await _row_counts(clean_test_language) == {
            "languages": 1,
            "bible_books": 66,
            "dictionaries": 1,
            "grammar_systems": 1,
        }

    @pytest.mark.asyncio
    async def test_books_exist_with_not_started_status(
        self, sqlite_client: AsyncClient, clean_test_language: str
    ):
        await sqlite_client.post("/api/new-language", params={"language": clean_test_language})

        books = (await sqlite_client.get(f"/api/bible-books/{clean_test_language}")).json()["books"]
        owned = [book for book in books if book["has_data"]]
        assert len(owned) == 66
        assert {book["translation_status"] for book in owned} == {"not_started"}

    @pytest.mark.asyncio
    async def test_dictionary_is_the_empty_one_with_code_derived_names(
        self, sqlite_client: AsyncClient, clean_test_language: str
    ):
        await sqlite_client.post("/api/new-language", params={"language": clean_test_language})

        entries = await sqlite_client.get(f"/api/dictionary/{clean_test_language}/entries")
        assert entries.status_code == 200, entries.text
        assert entries.json()["entries"] == []

        names = await run_db(
            lambda conn: conn.execute(
                "SELECT dictionary_name, language_name FROM dictionaries WHERE language_code = ?",
                (clean_test_language,),
            ).fetchone()
        )
        expected = clean_test_language.replace("_", " ").title()
        assert names == (f"{expected} Dictionary", expected)

    @pytest.mark.asyncio
    async def test_existing_dictionary_is_not_counted(
        self, sqlite_client: AsyncClient, clean_test_language: str
    ):
        # Creating a dictionary entry creates the dictionary row first.
        await sqlite_client.post(
            f"/api/dictionary/{clean_test_language}/entries",
            json={"word": "alpha", "definition": "first"},
        )

        response = await sqlite_client.post(
            "/api/new-language", params={"language": clean_test_language}
        )

        assert response.json()["documents_created"] == "68"

    @pytest.mark.asyncio
    async def test_a_language_row_that_exists_is_updated_not_counted(
        self, sqlite_client: AsyncClient, clean_test_language: str
    ):
        await sqlite_client.post("/api/new-language", params={"language": clean_test_language})
        await run_db(
            lambda conn: conn.execute(
                "UPDATE languages SET data = json_set(data, '$.status', 'inactive') "
                "WHERE language_code = ?",
                (clean_test_language,),
            ),
            write=True,
        )

        again = await sqlite_client.post(
            "/api/new-language", params={"language": clean_test_language}
        )

        assert again.json()["documents_created"] == "0"
        status = await run_db(
            lambda conn: conn.execute(
                "SELECT json_extract(data, '$.status'), json_extract(data, '$.updated_at') "
                "FROM languages WHERE language_code = ?",
                (clean_test_language,),
            ).fetchone()
        )
        assert status[0] == "active"
        assert status[1] is not None

    @pytest.mark.asyncio
    async def test_concurrent_requests_create_one_set_of_rows(
        self, sqlite_client: AsyncClient, clean_test_language: str
    ):
        responses = await asyncio.gather(
            *(
                sqlite_client.post("/api/new-language", params={"language": clean_test_language})
                for _ in range(2)
            )
        )

        assert [r.status_code for r in responses] == [200, 200]
        assert sum(int(r.json()["documents_created"]) for r in responses) == 69
        assert (await _row_counts(clean_test_language))["bible_books"] == 66

    @pytest.mark.asyncio
    async def test_a_failure_in_the_last_step_leaves_nothing(
        self, sqlite_client: AsyncClient, clean_test_language: str
    ):
        with patch("routes.new_language._grammar_document", side_effect=RuntimeError("boom")):
            response = await sqlite_client.post(
                "/api/new-language", params={"language": clean_test_language}
            )

        assert response.status_code == 500
        assert await _row_counts(clean_test_language) == {
            "languages": 0,
            "bible_books": 0,
            "dictionaries": 0,
            "grammar_systems": 0,
        }

    @pytest.mark.asyncio
    async def test_invalid_name_is_400(self, sqlite_client: AsyncClient):
        response = await sqlite_client.post("/api/new-language", params={"language": "bad/name"})
        assert response.status_code == 400

    @pytest.mark.asyncio
    async def test_trailing_newline_is_400(self, sqlite_client: AsyncClient):
        # Accepted, the newline would be stored as part of the language code.
        response = await sqlite_client.post("/api/new-language", params={"language": "abc\n"})
        assert response.status_code == 400
