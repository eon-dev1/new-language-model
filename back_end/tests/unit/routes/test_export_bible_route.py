# tests/unit/routes/test_export_bible_route.py
"""HTTP-level tests for POST /api/export-usfm."""

import uuid
from pathlib import Path

import pytest
from httpx import AsyncClient

from tests.helpers import write_usfm_book


@pytest.fixture
def clean_test_language() -> str:
    """A unique test language code. The temp database is discarded with the test."""
    return f"test_lang_{uuid.uuid4().hex[:8]}"


class TestExportUsfm:
    @pytest.mark.asyncio
    async def test_rejections_are_400(
        self, sqlite_client: AsyncClient, clean_test_language: str, tmp_path: Path
    ):
        unknown = await sqlite_client.post(
            "/api/export-usfm",
            json={"language_code": clean_test_language, "output_dir": str(tmp_path)},
        )
        assert unknown.status_code == 400

        base = await sqlite_client.post(
            "/api/export-usfm", json={"language_code": "english", "output_dir": str(tmp_path)}
        )
        assert base.status_code == 400

        write_usfm_book(tmp_path, "GEN", {1: {1: "x"}})
        await sqlite_client.post(
            "/api/import-bible",
            json={
                "language_code": clean_test_language,
                "language_name": "Exported",
                "usfm_directory": str(tmp_path),
            },
        )
        missing_dir = await sqlite_client.post(
            "/api/export-usfm",
            json={"language_code": clean_test_language, "output_dir": str(tmp_path / "absent")},
        )
        assert missing_dir.status_code == 400

    @pytest.mark.asyncio
    async def test_export_skips_cleared_verse(
        self, sqlite_client: AsyncClient, clean_test_language: str, tmp_path: Path
    ):
        source = tmp_path / "source"
        target = tmp_path / "target"
        source.mkdir()
        target.mkdir()
        write_usfm_book(source, "GEN", {1: {1: "first verse text", 2: "second verse text"}})
        await sqlite_client.post(
            "/api/import-bible",
            json={
                "language_code": clean_test_language,
                "language_name": "Exported",
                "usfm_directory": str(source),
            },
        )
        cleared = await sqlite_client.put(
            f"/api/verses/{clean_test_language}/genesis/1/2", json={"translated_text": ""}
        )
        assert cleared.status_code == 200, cleared.text

        response = await sqlite_client.post(
            "/api/export-usfm",
            json={"language_code": clean_test_language, "output_dir": str(target)},
        )
        assert response.status_code == 200, response.text
        assert response.json()["files_written"] == 1

        (exported,) = list(target.glob("*.usfm"))
        lines = exported.read_text(encoding="utf-8").splitlines()
        assert lines[0] == "\\id GEN Exported"
        assert "\\h Genesis" in lines
        assert "\\v 1 first verse text" in lines
        assert not any(line.startswith("\\v 2") for line in lines)
