"""
Tests for utils/chat_context.py against a seeded SQLite file.

Failure points targeted:
- No language_code → empty string (not crash)
- Stored document missing expected keys → graceful handling
- Context truncation at MAX_CONTEXT_CHARS
- Unknown view type → just returns language metadata
- Verse rows hold their text in english_text / translated_text
- A failing read gives no section instead of failing the request
"""

import pytest

from tests.helpers import seed_sqlite_bible_texts, seed_sqlite_dictionaries, seed_sqlite_languages
from utils import chat_context
from utils.chat_context import MAX_CONTEXT_CHARS, assemble_context


def _language(code="test", **fields) -> dict:
    return {
        "language_code": code,
        "language_name": "Test",
        "status": "active",
        "is_base_language": False,
        **fields,
    }


def _verse(language_code, verse, english_text=None, translated_text=None, chapter=1) -> dict:
    return {
        "language_code": language_code,
        "book_code": "genesis",
        "chapter": chapter,
        "verse": verse,
        "english_text": english_text,
        "translated_text": translated_text,
    }


class TestAssembleContext:
    async def test_no_language_returns_empty(self, sqlite_db):
        assert await assemble_context(language_code=None) == ""

    async def test_language_not_found_returns_empty(self, sqlite_db):
        assert await assemble_context(language_code="nonexistent") == ""

    async def test_language_header_shows_name_status_and_stats(self, sqlite_db):
        seed_sqlite_languages(
            sqlite_db,
            [
                _language(
                    "bughotu",
                    language_name="Bughotu",
                    translation_stats={
                        "books_started": 3,
                        "books_completed": 1,
                        "verses_translated": 40,
                        "verses_verified": 12,
                    },
                )
            ],
        )

        result = await assemble_context(language_code="bughotu")

        assert result == (
            "## Current Language: Bughotu (bughotu)\n"
            "Status: active\n"
            "Books: 3 started, 1 completed\n"
            "Verses: 40 translated, 12 verified"
        )

    async def test_language_code_lookup_is_case_insensitive(self, sqlite_db):
        seed_sqlite_languages(sqlite_db, [_language("bughotu", language_name="Bughotu")])

        assert "Bughotu" in await assemble_context(language_code="Bughotu")

    async def test_missing_keys_in_language_document(self, sqlite_db):
        seed_sqlite_languages(sqlite_db, [{"language_code": "test"}])

        result = await assemble_context(language_code="test")

        assert "## Current Language: test (test)" in result  # falls back to the code
        assert "Status: unknown" in result

    async def test_unknown_view_returns_just_metadata(self, sqlite_db):
        seed_sqlite_languages(sqlite_db, [_language()])

        result = await assemble_context(language_code="test", view="some_unknown_view")

        assert result == "## Current Language: Test (test)\nStatus: active"

    async def test_context_truncation(self, sqlite_db):
        """Context exceeding MAX_CONTEXT_CHARS gets truncated."""
        seed_sqlite_languages(
            sqlite_db, [_language(language_name="A" * (MAX_CONTEXT_CHARS + 1000))]
        )

        result = await assemble_context(language_code="test")

        assert len(result) <= MAX_CONTEXT_CHARS + 100  # allow for the truncation notice
        assert result.endswith("[Context truncated due to length]")


class TestBibleView:
    async def _context(self, language_code="test", chapter=1) -> str:
        return await assemble_context(
            language_code=language_code, book_code="genesis", chapter=chapter, view="bible_reader"
        )

    async def test_shows_english_and_target_text_on_the_right_lines(self, sqlite_db):
        seed_sqlite_languages(sqlite_db, [_language()])
        seed_sqlite_bible_texts(
            sqlite_db,
            [
                _verse("english", 1, english_text="In the beginning"),
                _verse("english", 2, english_text="And the earth was"),
                _verse("test", 1, translated_text="Long taim bipo"),
                _verse("test", 2, translated_text="Na graun i stap"),
            ],
        )

        result = await self._context()

        assert result.split("\n\n")[1].splitlines() == [
            "## Current View: Genesis Chapter 1",
            "v1 EN: In the beginning",
            "v1 TEST: Long taim bipo",
            "v2 EN: And the earth was",
            "v2 TEST: Na graun i stap",
        ]

    async def test_missing_row_and_empty_text_are_not_yet_translated(self, sqlite_db):
        seed_sqlite_languages(sqlite_db, [_language()])
        seed_sqlite_bible_texts(
            sqlite_db,
            [
                _verse("english", 1, english_text="One"),
                _verse("english", 2, english_text="Two"),
                _verse("english", 3, english_text="Three"),
                _verse("test", 1, translated_text="Wan"),
                _verse("test", 2, translated_text=""),  # row exists, text empty
                # verse 3 has no row
            ],
        )

        lines = (await self._context()).splitlines()

        assert "v1 TEST: Wan" in lines
        assert "v2 TEST: [not yet translated]" in lines
        assert "v3 TEST: [not yet translated]" in lines

    async def test_english_only_chapter(self, sqlite_db):
        seed_sqlite_languages(sqlite_db, [_language()])
        seed_sqlite_bible_texts(sqlite_db, [_verse("english", 1, english_text="One")])

        lines = (await self._context()).splitlines()

        assert "v1 EN: One" in lines
        assert "v1 TEST: [not yet translated]" in lines

    async def test_english_target_shows_english_text(self, sqlite_db):
        seed_sqlite_languages(sqlite_db, [_language("english", language_name="English")])
        seed_sqlite_bible_texts(sqlite_db, [_verse("english", 1, english_text="One")])

        lines = (await self._context("english")).splitlines()

        assert "v1 EN: One" in lines
        assert "v1 ENGLISH: One" in lines

    async def test_chapter_without_rows_adds_no_section(self, sqlite_db):
        seed_sqlite_languages(sqlite_db, [_language()])

        result = await self._context(chapter=7)

        assert result == "## Current Language: Test (test)\nStatus: active"


class TestDictionaryView:
    async def test_shows_first_fifty_by_word_with_total(self, sqlite_db):
        seed_sqlite_languages(sqlite_db, [_language()])
        words = [f"w{n:03d}" for n in range(60)]
        seed_sqlite_dictionaries(
            sqlite_db,
            [
                {
                    "language_code": "test",
                    # stored out of order: the sample must be the first 50 by word
                    "entries": [
                        {"word": word, "definition": f"def {word}", "part_of_speech": "noun"}
                        for word in reversed(words)
                    ],
                }
            ],
        )

        lines = (await assemble_context(language_code="test", view="dictionary")).splitlines()

        section = lines[lines.index("## Dictionary Sample (50 of 60 entries)") :]
        assert section[1] == "- w000 (noun): def w000"
        assert section[-1] == "- w049 (noun): def w049"
        assert len(section) == 51

    async def test_null_part_of_speech_renders_empty(self, sqlite_db):
        seed_sqlite_languages(sqlite_db, [_language()])
        seed_sqlite_dictionaries(
            sqlite_db,
            [{"language_code": "test", "entries": [{"word": "alpha", "definition": "first"}]}],
        )

        result = await assemble_context(language_code="test", view="dictionary")

        assert "- alpha (): first" in result

    async def test_language_without_entries_adds_no_section(self, sqlite_db):
        seed_sqlite_languages(sqlite_db, [_language()])
        seed_sqlite_dictionaries(sqlite_db, [{"language_code": "test", "entries": []}])

        result = await assemble_context(language_code="test", view="dictionary")

        assert "Dictionary" not in result


class TestGrammarView:
    async def test_lists_categories_and_truncates_descriptions(self, sqlite_db, grammar_store):
        seed_sqlite_languages(sqlite_db, [_language()])
        await grammar_store.seed(
            "test",
            {
                "language_name": "Test",
                "categories": {
                    "phonology": {
                        "description": "p" * 600,
                        "subcategories": [{"name": "vowels"}, "tones"],
                    },
                    "syntax": {"description": "", "subcategories": []},
                },
            },
        )

        result = await assemble_context(language_code="test", view="grammar")

        assert "## Grammar System Summary" in result
        assert "### Phonology\n" + "p" * 500 + "\n  - vowels\n  - tones" in result
        assert "p" * 501 not in result
        assert "Syntax" not in result  # nothing to show for it

    async def test_language_without_grammar_adds_no_section(self, sqlite_db):
        seed_sqlite_languages(sqlite_db, [_language()])

        result = await assemble_context(language_code="test", view="grammar")

        assert "Grammar" not in result


class TestReadFailures:
    @pytest.mark.parametrize(
        "helper",
        [
            chat_context._get_language_metadata,
            chat_context._get_dictionary_context,
            chat_context._get_grammar_context,
        ],
    )
    async def test_failing_read_gives_no_section(self, sqlite_db, monkeypatch, helper):
        async def failing_run_db(*args, **kwargs):
            raise RuntimeError("database is locked")

        monkeypatch.setattr(chat_context, "run_db", failing_run_db)

        assert await helper("test") is None

    async def test_failing_bible_read_gives_no_section(self, sqlite_db, monkeypatch):
        async def failing_run_db(*args, **kwargs):
            raise RuntimeError("database is locked")

        monkeypatch.setattr(chat_context, "run_db", failing_run_db)

        assert await chat_context._get_bible_context("test", "genesis", 1) is None
