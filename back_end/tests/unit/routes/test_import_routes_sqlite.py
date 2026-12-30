# tests/unit/routes/test_import_routes_sqlite.py
"""
Tests of what the import routes leave in SQLite, read back through ``run_db``.

Covers POST /api/import-bible and POST /api/ensure-base-language: the language
row, the ``bible_books`` rows (written by a step whose failure the routes turn
into a warning, so a wrong call would otherwise go unnoticed) and the base
language load flag.
"""

import json
import uuid
from pathlib import Path
from unittest.mock import patch

import pytest
import pytest_asyncio
from httpx import AsyncClient

from db_connector.sqlite_connection import run_db
from db_connector.sqlite_schema import seed_required_data
from routes import load_base_language
from tests.helpers import write_usfm_book
from utils.usfm_parser.usfm_importer import ImportResult

GENESIS = {1: {1: "In the beginning", 2: "The earth was empty", 3: "Light came"}}


@pytest.fixture
def language_code() -> str:
    return f"test_lang_{uuid.uuid4().hex[:8]}"


async def _language_doc(code: str) -> dict | None:
    row = await run_db(
        lambda conn: conn.execute(
            "SELECT data FROM languages WHERE language_code = ?", (code,)
        ).fetchone()
    )
    return json.loads(row[0]) if row else None


async def _book_codes(code: str) -> set[str]:
    rows = await run_db(
        lambda conn: conn.execute(
            "SELECT book_code FROM bible_books WHERE language_code = ?", (code,)
        ).fetchall()
    )
    return {row[0] for row in rows}


def _import_body(code: str, directory: Path, *, verified: bool = False) -> dict:
    return {
        "language_code": code,
        "language_name": "Imported Name",
        "usfm_directory": str(directory),
        "human_verified": verified,
    }


class TestImportBibleStorage:
    async def test_language_row_after_first_and_second_import(
        self, sqlite_client: AsyncClient, language_code, tmp_path
    ):
        write_usfm_book(tmp_path, "GEN", GENESIS)

        await sqlite_client.post(
            "/api/import-bible", json=_import_body(language_code, tmp_path, verified=True)
        )
        first = await _language_doc(language_code)
        assert first["language_name"] == "Imported Name"
        assert first["is_base_language"] is False
        assert first["translation_stats"]["verses_translated"] == 3
        assert first["translation_stats"]["verses_verified"] == 3
        assert first["translation_stats"]["books_started"] == 1

        await sqlite_client.post(
            "/api/import-bible", json=_import_body(language_code, tmp_path, verified=False)
        )
        second = await _language_doc(language_code)
        assert second["translation_stats"]["verses_translated"] == 3
        assert second["translation_stats"]["verses_verified"] == 0
        assert (
            second["translation_stats"]["last_updated"]
            != first["translation_stats"]["last_updated"]
        )
        assert second["created_at"] == first["created_at"]
        assert second["updated_at"] >= first["created_at"]

    async def test_bible_books_rows_exist_after_the_route(
        self, sqlite_client: AsyncClient, language_code, tmp_path
    ):
        write_usfm_book(tmp_path, "GEN", GENESIS, file_number=1)
        write_usfm_book(tmp_path, "MAT", GENESIS, file_number=40)

        response = await sqlite_client.post(
            "/api/import-bible", json=_import_body(language_code, tmp_path)
        )

        assert response.status_code == 200, response.text
        assert await _book_codes(language_code) == {"genesis", "matthew"}


class TestEnsureBaseLanguageStorage:
    @pytest_asyncio.fixture
    async def seeded_english(self, sqlite_db) -> dict:
        await run_db(seed_required_data, write=True)
        return await _language_doc("english")

    @pytest_asyncio.fixture
    async def seeded_english_id(self, seeded_english) -> str:
        return (await run_db(lambda conn: conn.execute("SELECT id FROM languages").fetchone()))[0]

    @staticmethod
    def _bundled(tmp_path: Path, *, with_rejected_file: bool = False) -> Path:
        directory = tmp_path / "bundled"
        directory.mkdir()
        write_usfm_book(directory, "GEN", GENESIS, file_number=1)
        write_usfm_book(directory, "MAT", GENESIS, file_number=40)
        if with_rejected_file:
            write_usfm_book(directory, "FRT", {1: {1: "front matter"}}, file_number=0)
        return directory

    async def test_full_load_sets_the_flag_and_keeps_the_seeded_row(
        self, sqlite_client: AsyncClient, seeded_english, seeded_english_id, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(load_base_language, "BUNDLED_ENGLISH_USFM", self._bundled(tmp_path))
        # A key the load does not write: translation_stats is replaced whole.
        await run_db(
            lambda conn: conn.execute(
                "UPDATE languages SET data = json_set(data, '$.translation_stats.stale_key', 1) "
                "WHERE language_code = 'english'"
            ),
            write=True,
        )

        response = await sqlite_client.post("/api/ensure-base-language", json={})

        assert response.status_code == 200, response.text
        assert response.json()["already_loaded"] is False
        assert response.json()["verses_imported"] == 6
        english = await _language_doc("english")
        # Decoded values, not just truthy: a bound Python bool would decode as 1.
        assert english["base_language_load_complete"] is True
        assert english["is_base_language"] is True
        assert english["created_at"] == seeded_english["created_at"]
        assert english["status"] == seeded_english["status"]
        assert english["metadata"]["source"] == "NET Bible"
        assert english["metadata"]["creator"] == "bundled_import"
        assert english["translation_stats"]["verses_translated"] == 6
        assert english["translation_stats"]["books_completed"] == 0
        assert "stale_key" not in english["translation_stats"]
        assert english["total_verses"] == 6
        ids = await run_db(lambda conn: conn.execute("SELECT id FROM languages").fetchall())
        assert ids == [(seeded_english_id,)]
        assert await _book_codes("english") == {"genesis", "matthew"}

    async def test_second_call_takes_the_fast_path(
        self, sqlite_client: AsyncClient, seeded_english, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(load_base_language, "BUNDLED_ENGLISH_USFM", self._bundled(tmp_path))
        await sqlite_client.post("/api/ensure-base-language", json={})

        async def must_not_run(*args, **kwargs):
            raise AssertionError("the fast path called the importer")

        monkeypatch.setattr(load_base_language, "import_usfm_directory", must_not_run)
        second = await sqlite_client.post("/api/ensure-base-language", json={})

        assert second.status_code == 200, second.text
        assert second.json()["already_loaded"] is True

    async def test_parse_rejections_do_not_block_the_flag(
        self, sqlite_client: AsyncClient, seeded_english, tmp_path, monkeypatch
    ):
        """A healthy install always has rejected files (front matter, deuterocanon)."""
        monkeypatch.setattr(
            load_base_language,
            "BUNDLED_ENGLISH_USFM",
            self._bundled(tmp_path, with_rejected_file=True),
        )

        response = await sqlite_client.post("/api/ensure-base-language", json={})

        assert response.json()["warnings"] == []
        assert (await _language_doc("english"))["base_language_load_complete"] is True

    async def test_a_failed_file_leaves_the_flag_false_and_the_next_call_retries(
        self, sqlite_client: AsyncClient, seeded_english, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(load_base_language, "BUNDLED_ENGLISH_USFM", self._bundled(tmp_path))
        calls = []

        async def one_file_failed(*args, **kwargs):
            calls.append(kwargs)
            return ImportResult(
                verses_imported=3,
                books_processed=1,
                errors=["Database import error: boom"],
                failed_files=["40-MATtest.usfm"],
            )

        monkeypatch.setattr(load_base_language, "import_usfm_directory", one_file_failed)

        first = await sqlite_client.post("/api/ensure-base-language", json={})

        assert first.json()["already_loaded"] is False
        assert "Some books failed to import" in first.json()["warnings"]
        assert (await _language_doc("english"))["base_language_load_complete"] is False

        second = await sqlite_client.post("/api/ensure-base-language", json={})

        assert second.json()["already_loaded"] is False
        assert len(calls) == 2

    async def test_sync_failure_becomes_a_warning(
        self, sqlite_client: AsyncClient, seeded_english, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(load_base_language, "BUNDLED_ENGLISH_USFM", self._bundled(tmp_path))

        with patch(
            "utils.usfm_parser.usfm_book_codes.get_all_book_codes",
            side_effect=RuntimeError("boom"),
        ):
            response = await sqlite_client.post("/api/ensure-base-language", json={})

        assert response.status_code == 200, response.text
        assert "Bible books sync failed" in response.json()["warnings"]
