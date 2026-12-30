# tests/unit/routes/test_export_bible_storage.py
"""SQLite-backed tests for POST /api/export-usfm."""

from pathlib import Path

import pytest
from httpx import AsyncClient

from tests.helpers import seed_sqlite_bible_books, seed_sqlite_bible_texts, seed_sqlite_languages


def _verse(chapter: int, verse: int, text: str | None) -> dict:
    return {
        "language_code": "kope",
        "book_code": "genesis",
        "chapter": chapter,
        "verse": verse,
        "translated_text": text,
    }


def _lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines()


def _exported_files(directory: Path) -> list[Path]:
    return sorted(directory.glob("*.usfm"))


@pytest.fixture
def seeded_kope(sqlite_db):
    seed_sqlite_languages(sqlite_db, [{"language_code": "kope", "language_name": "Kope"}])


class TestExportStorage:
    @pytest.mark.asyncio
    async def test_null_text_verse_is_skipped_and_stored_book_name_used(
        self, sqlite_client: AsyncClient, sqlite_db, seeded_kope, tmp_path: Path
    ):
        seed_sqlite_bible_texts(
            sqlite_db, [_verse(1, 1, "first"), _verse(1, 2, None), _verse(2, 1, "third")]
        )
        seed_sqlite_bible_books(
            sqlite_db,
            [{"language_code": "kope", "book_code": "genesis", "book_name": "Kope Genesis"}],
        )

        response = await sqlite_client.post(
            "/api/export-usfm", json={"language_code": "kope", "output_dir": str(tmp_path)}
        )

        assert response.status_code == 200, response.text
        assert response.json()["files_written"] == 1
        (exported,) = _exported_files(tmp_path)
        assert exported.name == "001-GENkope.usfm"
        lines = _lines(exported)
        assert "\\h Kope Genesis" in lines
        assert lines[lines.index("\\c 1") + 2 :] == ["\\v 1 first", "\\c 2", "\\p", "\\v 1 third"]

    @pytest.mark.asyncio
    async def test_without_a_stored_name_the_display_name_is_used(
        self, sqlite_client: AsyncClient, sqlite_db, seeded_kope, tmp_path: Path
    ):
        seed_sqlite_bible_texts(sqlite_db, [_verse(1, 1, "first")])

        await sqlite_client.post(
            "/api/export-usfm", json={"language_code": "kope", "output_dir": str(tmp_path)}
        )

        (exported,) = _exported_files(tmp_path)
        assert "\\h Genesis" in _lines(exported)

    @pytest.mark.asyncio
    async def test_a_book_with_only_empty_verses_writes_no_file(
        self, sqlite_client: AsyncClient, sqlite_db, seeded_kope, tmp_path: Path
    ):
        seed_sqlite_bible_texts(sqlite_db, [_verse(1, 1, None), _verse(1, 2, "")])

        response = await sqlite_client.post(
            "/api/export-usfm", json={"language_code": "kope", "output_dir": str(tmp_path)}
        )

        assert response.json()["files_written"] == 0
        assert _exported_files(tmp_path) == []

    @pytest.mark.asyncio
    async def test_unknown_language_and_base_language_are_400(
        self, sqlite_client: AsyncClient, sqlite_db, tmp_path: Path
    ):
        seed_sqlite_languages(
            sqlite_db,
            [{"language_code": "english", "language_name": "English", "is_base_language": True}],
        )

        for code in ("nowhere", "english"):
            response = await sqlite_client.post(
                "/api/export-usfm", json={"language_code": code, "output_dir": str(tmp_path)}
            )
            assert response.status_code == 400, code
