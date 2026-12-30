# tests/test_usfm_importer.py
"""Tests for USFM import into SQLite."""

import json
from pathlib import Path
from unittest.mock import patch

from db_connector.sqlite_connection import run_db
from db_connector.sqlite_schema import init_schema
from tests.helpers import write_usfm_book
from utils.usfm_parser import usfm_importer
from utils.usfm_parser.usfm_importer import (
    _verse_to_row,
    import_usfm_directory,
    import_usfm_file,
)
from utils.usfm_parser.usfm_parser import ParsedVerse, ParseResult

GENESIS = {1: {1: "In the beginning", 2: "The earth was empty"}}


def _verse(text: str = "In the beginning", verse: int = 1, footnotes=None) -> ParsedVerse:
    return ParsedVerse(
        book_code="genesis",
        book_name="Genesis",
        usfm_code="GEN",
        chapter=1,
        verse=verse,
        raw_text="raw",
        clean_text=text,
        footnotes=footnotes or [],
    )


async def _rows(db_path: Path | None = None, language_code: str | None = None) -> list[dict]:
    def read(conn):
        conn.row_factory = lambda cursor, row: {
            column[0]: value for column, value in zip(cursor.description, row, strict=True)
        }
        return conn.execute(
            "SELECT * FROM bible_texts WHERE (? IS NULL OR language_code = ?) "
            "ORDER BY language_code, book_code, chapter, verse",
            (language_code, language_code),
        ).fetchall()

    return await run_db(read, db_path)


class TestVerseToRow:
    def test_english_verse_fills_english_text(self):
        row = _verse_to_row(_verse(), "english")

        assert row["language_code"] == "english"
        assert row["book_code"] == "genesis"
        assert row["chapter"] == 1
        assert row["verse"] == 1
        assert row["english_text"] == "In the beginning"
        assert row["translated_text"] == ""

    def test_other_language_fills_translated_text(self):
        row = _verse_to_row(_verse(), "kope")

        assert row["language_code"] == "kope"
        assert row["english_text"] == ""
        assert row["translated_text"] == "In the beginning"

    def test_language_name_falls_back_to_code(self):
        assert _verse_to_row(_verse(), "kope")["language_name"] == "kope"
        assert _verse_to_row(_verse(), "kope", "Kope")["language_name"] == "Kope"

    def test_timestamps_are_stored_strings(self):
        row = _verse_to_row(_verse(), "english")
        assert isinstance(row["updated_at"], str)
        assert row["created_at"] == row["updated_at"]

    def test_human_verified_defaults_to_false(self):
        assert _verse_to_row(_verse(), "english")["human_verified"] is False
        assert _verse_to_row(_verse(), "english", human_verified=True)["human_verified"] is True

    def test_human_verified_does_not_affect_text_fields(self):
        unverified = _verse_to_row(_verse(), "english", human_verified=False)
        verified = _verse_to_row(_verse(), "english", human_verified=True)
        assert verified["english_text"] == unverified["english_text"]
        assert verified["translated_text"] == unverified["translated_text"]


class TestImportFile:
    async def test_first_import_counts_and_rows(self, sqlite_db, tmp_path):
        path = write_usfm_book(tmp_path, "GEN", GENESIS)

        result = await import_usfm_file(path, language_code="kope", language_name="Kope")

        assert (result.verses_imported, result.verses_updated) == (2, 0)
        assert result.books_processed == 1
        assert result.success
        assert result.errors == []
        assert result.failed_files == []
        rows = await _rows(language_code="kope")
        assert [(r["book_code"], r["chapter"], r["verse"]) for r in rows] == [
            ("genesis", 1, 1),
            ("genesis", 1, 2),
        ]
        assert {r["language_name"] for r in rows} == {"Kope"}

    async def test_identical_reimport_counts_every_row_as_updated(self, sqlite_db, tmp_path):
        path = write_usfm_book(tmp_path, "GEN", GENESIS)
        await import_usfm_file(path, language_code="kope")

        result = await import_usfm_file(path, language_code="kope")

        assert (result.verses_imported, result.verses_updated) == (0, 2)
        assert len(await _rows(language_code="kope")) == 2

    async def test_repeated_verse_in_one_file_counts_as_updated(self, sqlite_db, tmp_path):
        path = write_usfm_book(tmp_path, "GEN", GENESIS)
        parsed = ParseResult(
            verses=[_verse("first", 1), _verse("again", 1), _verse("other", 2)], books_parsed=1
        )

        with patch.object(usfm_importer, "parse_usfm_file", return_value=parsed):
            result = await import_usfm_file(path, language_code="kope")

        assert (result.verses_imported, result.verses_updated) == (2, 1)
        assert [r["translated_text"] for r in await _rows(language_code="kope")] == [
            "again",
            "other",
        ]

    async def test_text_lands_in_the_column_for_its_language(self, sqlite_db, tmp_path):
        path = write_usfm_book(tmp_path, "GEN", {1: {1: "text"}})
        await import_usfm_file(path, language_code="english", language_name="English")
        await import_usfm_file(path, language_code="kope")

        english, kope = await _rows()
        assert (english["english_text"], english["translated_text"]) == ("text", "")
        assert (kope["english_text"], kope["translated_text"]) == ("", "text")

    async def test_reimport_keeps_identity_and_replaces_the_rest(self, sqlite_db, tmp_path):
        path = write_usfm_book(tmp_path, "GEN", {1: {1: "old text"}})
        await import_usfm_file(path, language_code="kope", human_verified=True)
        (before,) = await _rows(language_code="kope")

        write_usfm_book(tmp_path, "GEN", {1: {1: "new text"}})
        await import_usfm_file(path, language_code="kope", human_verified=False)
        (after,) = await _rows(language_code="kope")

        assert after["id"] == before["id"]
        assert after["created_at"] == before["created_at"]
        assert after["updated_at"] != before["updated_at"]
        assert after["translated_text"] == "new text"
        assert before["human_verified"] == 1
        assert after["human_verified"] == 0

    async def test_reimport_replaces_english_text(self, sqlite_db, tmp_path):
        path = write_usfm_book(tmp_path, "GEN", {1: {1: "old text"}})
        await import_usfm_file(path, language_code="english", language_name="English")
        write_usfm_book(tmp_path, "GEN", {1: {1: "new text"}})
        await import_usfm_file(path, language_code="english", language_name="English")

        (row,) = await _rows(language_code="english")
        assert row["english_text"] == "new text"

    async def test_footnotes_round_trip_in_the_converters_form(self, sqlite_db, tmp_path):
        path = write_usfm_book(tmp_path, "GEN", {1: {1: "text"}})
        parsed = ParseResult(
            verses=[_verse("text", 1, footnotes=["“x”"]), _verse("plain", 2)],
            books_parsed=1,
        )

        with patch.object(usfm_importer, "parse_usfm_file", return_value=parsed):
            await import_usfm_file(path, language_code="kope")

        with_note, without_note = await _rows(language_code="kope")
        # Stored as the converter stores it: non-ASCII escaped, default separators.
        assert with_note["footnotes"] == '["\\u201cx\\u201d"]'
        assert json.loads(with_note["footnotes"]) == ["“x”"]
        assert without_note["footnotes"] == "[]"

    async def test_missing_file_is_a_parse_error_not_a_failed_file(self, sqlite_db):
        result = await import_usfm_file("/nonexistent/file.usfm")

        assert result.books_processed == 0
        assert result.errors
        assert result.failed_files == []
        assert not result.success

    async def test_failing_row_leaves_nothing_of_the_file(self, sqlite_db, tmp_path):
        path = write_usfm_book(tmp_path, "GEN", GENESIS)

        with patch.object(usfm_importer, "_verse_to_row", side_effect=["GEN", "GEN"]):
            result = await import_usfm_file(path, language_code="kope")

        assert result.errors
        assert result.failed_files == [str(path)]
        assert not result.success
        assert await _rows() == []

    async def test_write_failure_rolls_back_rows_already_written(self, sqlite_db, tmp_path):
        path = write_usfm_book(tmp_path, "GEN", GENESIS)
        real_row = _verse_to_row

        def second_row_is_bad(verse, *args, **kwargs):
            row = real_row(verse, *args, **kwargs)
            return {**row, "book_code": "NOT VALID"} if verse.verse == 2 else row

        with patch.object(usfm_importer, "_verse_to_row", side_effect=second_row_is_bad):
            result = await import_usfm_file(path, language_code="kope")

        assert result.failed_files == [str(path)]
        assert await _rows() == []

    async def test_db_path_reaches_only_the_given_file(self, sqlite_db, tmp_path):
        scratch = tmp_path / "scratch.sqlite3"
        await run_db(init_schema, scratch, write=True)
        path = write_usfm_book(tmp_path, "GEN", GENESIS)

        result = await import_usfm_file(path, language_code="kope", db_path=scratch)

        assert result.verses_imported == 2
        assert len(await _rows(scratch)) == 2
        assert await _rows() == []


class TestImportDirectory:
    async def test_imports_every_file(self, sqlite_db, tmp_path):
        write_usfm_book(tmp_path, "GEN", GENESIS, file_number=1)
        write_usfm_book(tmp_path, "MAT", GENESIS, file_number=40)

        result = await import_usfm_directory(tmp_path, language_code="kope")

        assert result.books_processed == 2
        assert result.verses_imported == 4
        assert result.success
        assert result.failed_files == []

    async def test_directory_not_found(self, sqlite_db):
        result = await import_usfm_directory("/nonexistent/directory")

        assert result.books_processed == 0
        assert result.errors
        assert not result.success

    async def test_empty_directory(self, sqlite_db, tmp_path):
        result = await import_usfm_directory(tmp_path)

        assert result.errors
        assert not result.success

    async def test_rejected_file_is_an_error_but_not_a_failed_file(self, sqlite_db, tmp_path):
        write_usfm_book(tmp_path, "FRT", {1: {1: "front matter"}}, file_number=0)
        write_usfm_book(tmp_path, "GEN", GENESIS, file_number=1)

        result = await import_usfm_directory(tmp_path, language_code="kope")

        assert result.verses_imported == 2
        assert len(result.errors) == 1
        assert "FRT" in result.errors[0]
        assert result.failed_files == []

    async def test_a_failing_file_does_not_stop_the_next(self, sqlite_db, tmp_path):
        first = write_usfm_book(tmp_path, "GEN", GENESIS, file_number=1)
        write_usfm_book(tmp_path, "MAT", GENESIS, file_number=40)
        real_row = _verse_to_row

        def fail_for_genesis(verse, *args, **kwargs):
            return "GEN" if verse.book_code == "genesis" else real_row(verse, *args, **kwargs)

        with patch.object(usfm_importer, "_verse_to_row", side_effect=fail_for_genesis):
            result = await import_usfm_directory(tmp_path, language_code="kope")

        assert result.failed_files == [str(first)]
        assert result.verses_imported == 2
        assert {r["book_code"] for r in await _rows()} == {"matthew"}

    async def test_human_verified_reaches_every_row(self, sqlite_db, tmp_path):
        write_usfm_book(tmp_path, "GEN", GENESIS, file_number=1)
        write_usfm_book(tmp_path, "MAT", GENESIS, file_number=40)

        await import_usfm_directory(tmp_path, language_code="kope", human_verified=True)

        assert {r["human_verified"] for r in await _rows()} == {1}
