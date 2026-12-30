# tests/unit/routes/test_import_bible_route.py
"""
HTTP-level tests for POST /api/import-bible and POST /api/ensure-base-language.

Black-box: every assertion goes through a route. Files are written into a
``tmp_path`` directory; nothing here loads the real English data.
"""

import uuid
from pathlib import Path

import pytest
from httpx import AsyncClient

from routes import load_base_language
from tests.helpers import seed_sqlite_languages, write_usfm_book


@pytest.fixture
def clean_test_language() -> str:
    """A unique test language code. The temp database is discarded with the test."""
    return f"test_lang_{uuid.uuid4().hex[:8]}"


GENESIS = {
    1: {1: "In the beginning God made things", 2: "The earth zzfound empty", 3: "Light came"}
}


def _import_body(code: str, directory: Path, *, verified: bool = False) -> dict:
    return {
        "language_code": code,
        "language_name": "Imported Name",
        "usfm_directory": str(directory),
        "human_verified": verified,
    }


class TestImportBible:
    @pytest.mark.asyncio
    async def test_first_import_is_visible_through_every_reader(
        self, sqlite_client: AsyncClient, clean_test_language: str, tmp_path: Path
    ):
        write_usfm_book(tmp_path, "GEN", GENESIS)

        response = await sqlite_client.post(
            "/api/import-bible", json=_import_body(clean_test_language, tmp_path)
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["verses_imported"] == 3
        assert body["verses_updated"] == 0
        assert body["books_processed"] == 1
        assert body["is_reimport"] is False
        assert body["message"] == "Imported 3 verses from 1 books"

        chapter = await sqlite_client.get(f"/api/verses/{clean_test_language}/genesis/1")
        assert [v["translated_text"] for v in chapter.json()["verses"]] == [
            "In the beginning God made things",
            "The earth zzfound empty",
            "Light came",
        ]

        books = (await sqlite_client.get(f"/api/bible-books/{clean_test_language}")).json()["books"]
        genesis = next(book for book in books if book["book_code"] == "genesis")
        assert genesis["has_data"] is True
        assert genesis["translation_status"] == "imported"
        assert genesis["total_verses"] == 3
        assert genesis["total_chapters"] == 1

        languages = (await sqlite_client.get("/api/languages")).json()["languages"]
        listed = next(lang for lang in languages if lang["language_code"] == clean_test_language)
        assert listed["language_name"] == "Imported Name"
        assert listed["total_verses"] == 3

        search = await sqlite_client.get(
            f"/api/verses/{clean_test_language}/search", params={"q": "ZZFOUND"}
        )
        assert [(r["book_code"], r["chapter"], r["verse"]) for r in search.json()["results"]] == [
            ("genesis", 1, 2)
        ]

    @pytest.mark.asyncio
    async def test_reimport_and_added_verse_counts(
        self, sqlite_client: AsyncClient, clean_test_language: str, tmp_path: Path
    ):
        write_usfm_book(tmp_path, "GEN", GENESIS)
        body = _import_body(clean_test_language, tmp_path)
        assert (await sqlite_client.post("/api/import-bible", json=body)).status_code == 200

        again = (await sqlite_client.post("/api/import-bible", json=body)).json()
        assert again["verses_imported"] == 0
        assert again["verses_updated"] == 3
        assert again["is_reimport"] is True
        assert again["message"] == "Updated 3 existing verses in 1 books"

        write_usfm_book(tmp_path, "GEN", {1: {**GENESIS[1], 4: "Waters moved"}})
        more = (await sqlite_client.post("/api/import-bible", json=body)).json()
        assert more["verses_imported"] == 1
        assert more["verses_updated"] == 3
        assert more["is_reimport"] is False
        assert more["message"] == (
            "Imported 1 new verses, updated 3 existing verses across 1 books"
        )

    @pytest.mark.asyncio
    async def test_human_verified_follows_the_argument_on_reimport(
        self, sqlite_client: AsyncClient, clean_test_language: str, tmp_path: Path
    ):
        write_usfm_book(tmp_path, "GEN", GENESIS)
        url = f"/api/verses/{clean_test_language}/genesis/1"

        await sqlite_client.post(
            "/api/import-bible", json=_import_body(clean_test_language, tmp_path, verified=True)
        )
        flags = [v["human_verified"] for v in (await sqlite_client.get(url)).json()["verses"]]
        assert flags == [True, True, True]

        await sqlite_client.post(
            "/api/import-bible", json=_import_body(clean_test_language, tmp_path, verified=False)
        )
        flags = [v["human_verified"] for v in (await sqlite_client.get(url)).json()["verses"]]
        assert flags == [False, False, False]

    @pytest.mark.asyncio
    async def test_missing_directory_and_file_path_are_400(
        self, sqlite_client: AsyncClient, clean_test_language: str, tmp_path: Path
    ):
        missing = await sqlite_client.post(
            "/api/import-bible", json=_import_body(clean_test_language, tmp_path / "absent")
        )
        assert missing.status_code == 400

        a_file = write_usfm_book(tmp_path, "GEN", GENESIS)
        not_a_directory = await sqlite_client.post(
            "/api/import-bible", json=_import_body(clean_test_language, a_file)
        )
        assert not_a_directory.status_code == 400


class TestEnsureBaseLanguage:
    @pytest.mark.asyncio
    async def test_unsupported_code_is_400(self, sqlite_client: AsyncClient):
        response = await sqlite_client.post(
            "/api/ensure-base-language", json={"language_code": "klingon"}
        )
        assert response.status_code == 400

    @pytest.mark.asyncio
    async def test_already_loaded_returns_without_importing(
        self, sqlite_client: AsyncClient, sqlite_db, monkeypatch
    ):
        """The fast path must not import: the importer is replaced with one that fails."""
        seed_sqlite_languages(
            sqlite_db,
            [
                {
                    "language_code": "english",
                    "language_name": "English",
                    "is_base_language": True,
                    "base_language_load_complete": True,
                }
            ],
        )

        async def must_not_run(*args, **kwargs):
            raise AssertionError("the fast path called the importer")

        monkeypatch.setattr(load_base_language, "import_usfm_directory", must_not_run)

        response = await sqlite_client.post("/api/ensure-base-language", json={})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["already_loaded"] is True
        assert body["verses_imported"] == 0
