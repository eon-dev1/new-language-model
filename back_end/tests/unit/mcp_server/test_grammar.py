"""
Behavior tests for mcp_server/tools/grammar.py (list, get and update of grammar
categories), against a temporary SQLite database.

They were written against the Mongo-backed tools first and run unchanged on the
SQLite-backed ones.

Grammar documents are seeded and read back through ``grammar_store`` (see
``tests/conftest.py``), so test bodies do not name a database. The language the
tools validate against is created by the ``lang`` fixture.

One document per language holds five categories: phonology, morphology, syntax,
semantics, discourse. Plain-string items are legal in stored documents (the
tool's own input model writes ``notes`` and ``examples`` as lists of strings),
and ``get`` returns stored items as they are.
"""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from mcp_server.tools.grammar import (
    get_grammar_category,
    list_grammar_categories,
    update_grammar_category,
)
from tests.helpers import as_utc, seed_sqlite_languages

CATEGORY_NAMES = ["phonology", "morphology", "syntax", "semantics", "discourse"]
OLD_TIMESTAMP = "2020-01-01T00:00:00+00:00"


# === Fixtures ===


@pytest.fixture
def lang(sqlite_db):
    """A unique language code that exists as a language."""
    code = f"test_gram_{uuid.uuid4().hex[:8]}"
    seed_sqlite_languages(
        sqlite_db,
        [
            {
                "language_code": code,
                "language_name": "Test Grammar Language",
                "is_base_language": False,
                "status": "active",
            }
        ],
    )
    return code


# === Helpers ===


def _category(**fields) -> dict:
    category = {"description": "", "subcategories": [], "notes": [], "examples": []}
    category.update(fields)
    return category


def _document(language_code: str, **categories: dict) -> dict:
    """A stored grammar document holding exactly the given categories."""
    return {
        "language_code": language_code,
        "language_name": "Test Grammar Language",
        "grammar_system_name": "Test Grammar System",
        "created_at": "2024-01-02T03:04:05+00:00",
        "categories": categories,
    }


def _is_recent(value) -> bool:
    return abs(datetime.now(UTC) - as_utc(value)) < timedelta(minutes=2)


async def _stored_categories(grammar_store, code: str) -> dict:
    stored = await grammar_store.read(code)
    assert stored is not None, "expected a grammar document"
    return stored["categories"]


# === list_grammar_categories ===


class TestListGrammarCategories:
    @pytest.mark.asyncio
    async def test_language_not_found(self, sqlite_db):
        result = await list_grammar_categories("no_such_language_xyz")

        assert result["error"]["code"] == "not_found"

    @pytest.mark.asyncio
    async def test_no_grammar_document_gives_empty_list(self, lang):
        result = await list_grammar_categories(lang)

        assert result["categories"] == []
        assert result["count"] == 0

    @pytest.mark.asyncio
    async def test_lists_the_five_categories(self, grammar_store, lang):
        await grammar_store.seed(lang, _document(lang, phonology=_category(description="Vowels")))

        result = await list_grammar_categories(lang)

        assert result["count"] == 5
        assert {c["name"] for c in result["categories"]} == set(CATEGORY_NAMES)
        assert len(result["categories"]) == 5
        phonology = next(c for c in result["categories"] if c["name"] == "phonology")
        assert phonology["description"] == "Vowels"

    @pytest.mark.asyncio
    async def test_has_content_counts_description_notes_and_examples_only(
        self, grammar_store, lang
    ):
        await grammar_store.seed(
            lang,
            _document(
                lang,
                phonology=_category(description="text"),
                morphology=_category(notes=["a note"]),
                syntax=_category(examples=["an example"]),
                # Subcategories alone do not count: pinned as it is today.
                semantics=_category(subcategories=[{"name": "x"}]),
                discourse=_category(),
            ),
        )

        result = await list_grammar_categories(lang)

        has_content = {c["name"]: c["has_content"] for c in result["categories"]}
        assert has_content == {
            "phonology": True,
            "morphology": True,
            "syntax": True,
            "semantics": False,
            "discourse": False,
        }

    @pytest.mark.asyncio
    async def test_category_missing_from_the_document_has_no_content(self, grammar_store, lang):
        await grammar_store.seed(lang, _document(lang, phonology=_category(description="x")))

        result = await list_grammar_categories(lang)

        syntax = next(c for c in result["categories"] if c["name"] == "syntax")
        assert syntax == {"name": "syntax", "has_content": False, "description": ""}

    @pytest.mark.asyncio
    async def test_language_code_is_case_insensitive(self, grammar_store, lang):
        await grammar_store.seed(lang, _document(lang, phonology=_category(description="x")))

        result = await list_grammar_categories(lang.upper())

        assert result["count"] == 5


# === get_grammar_category ===


class TestGetGrammarCategory:
    @pytest.mark.asyncio
    async def test_invalid_category(self, lang):
        result = await get_grammar_category(lang, "invalid_category")

        assert result["error"]["code"] == "invalid_category"

    @pytest.mark.asyncio
    async def test_language_not_found(self, sqlite_db):
        result = await get_grammar_category("no_such_language_xyz", "phonology")

        assert result["error"]["code"] == "not_found"

    @pytest.mark.asyncio
    async def test_no_grammar_document_is_not_found(self, lang):
        result = await get_grammar_category(lang, "phonology")

        assert result["error"]["code"] == "not_found"
        assert result["error"]["details"] == {"language_code": lang}

    @pytest.mark.asyncio
    async def test_returns_stored_content(self, grammar_store, lang):
        stored = _category(
            description="Hebrew sound system",
            subcategories=[{"name": "consonants", "content": "22", "examples": []}],
            notes=[{"text": "note", "human_verified": True}],
            examples=[{"source_text": "a", "english": "b", "analysis": "c"}],
            human_verified=True,
        )
        await grammar_store.seed(lang, _document(lang, phonology=stored))

        result = await get_grammar_category(lang, "phonology")

        assert result == {
            "name": "phonology",
            "description": "Hebrew sound system",
            "subcategories": stored["subcategories"],
            "notes": stored["notes"],
            "examples": stored["examples"],
            "human_verified": True,
        }

    @pytest.mark.asyncio
    async def test_category_missing_from_the_document_returns_defaults(self, grammar_store, lang):
        await grammar_store.seed(lang, _document(lang, phonology=_category(description="x")))

        result = await get_grammar_category(lang, "syntax")

        assert result == {
            "name": "syntax",
            "description": "",
            "subcategories": [],
            "notes": [],
            "examples": [],
            "human_verified": False,
        }

    @pytest.mark.asyncio
    async def test_plain_strings_are_returned_verbatim(self, grammar_store, lang):
        stored = _category(
            subcategories=["plain subcategory"], notes=["plain note"], examples=["plain example"]
        )
        await grammar_store.seed(lang, _document(lang, morphology=stored))

        result = await get_grammar_category(lang, "morphology")

        assert result["subcategories"] == ["plain subcategory"]
        assert result["notes"] == ["plain note"]
        assert result["examples"] == ["plain example"]


# === update_grammar_category ===


class TestUpdateGrammarCategory:
    @pytest.mark.asyncio
    async def test_language_not_found_creates_nothing(self, sqlite_db, grammar_store):
        result = await update_grammar_category(
            "no_such_language_xyz", "phonology", {"notes": ["x"]}
        )

        assert result["error"]["code"] == "not_found"
        assert await grammar_store.read("no_such_language_xyz") is None

    @pytest.mark.asyncio
    async def test_invalid_category_creates_nothing(self, grammar_store, lang):
        result = await update_grammar_category(lang, "invalid_category", {"notes": []})

        assert result["error"]["code"] == "invalid_category"
        assert await grammar_store.read(lang) is None

    @pytest.mark.asyncio
    async def test_missing_document_is_created_with_five_categories(self, grammar_store, lang):
        content = {
            "description": "English phonology",
            "notes": ["44 phonemes"],
            "subcategories": [{"name": "vowels", "content": "12"}],
        }

        # An upper-case code: validation folds case, and the document is stored lower-case.
        result = await update_grammar_category(lang.upper(), "phonology", content)

        assert result["success"] is True
        stored = await grammar_store.read(lang)
        assert stored["language_code"] == lang
        assert _is_recent(stored["created_at"])
        assert set(stored["categories"]) == set(CATEGORY_NAMES)
        target = stored["categories"]["phonology"]
        assert target["description"] == "English phonology"
        assert target["notes"] == ["44 phonemes"]
        assert target["subcategories"] == [{"name": "vowels", "content": "12"}]
        assert target["examples"] == []
        assert _is_recent(target["updated_at"])
        for name in CATEGORY_NAMES[1:]:
            other = stored["categories"][name]
            assert other["description"] == ""
            assert other["notes"] == []
            assert other["examples"] == []
            assert other["subcategories"] == []

    @pytest.mark.asyncio
    async def test_return_value_has_a_parseable_timestamp(self, lang):
        result = await update_grammar_category(lang, "syntax", {"notes": ["n"]})

        assert set(result) == {"success", "updated_at"}
        assert result["success"] is True
        assert _is_recent(result["updated_at"])

    @pytest.mark.asyncio
    async def test_existing_document_changes_only_supplied_fields(self, grammar_store, lang):
        phonology = _category(
            description="keep me",
            notes=["old note"],
            examples=["keep example"],
            subcategories=[{"name": "keep"}],
            human_verified=True,
            updated_at=OLD_TIMESTAMP,
        )
        syntax = _category(description="other category", notes=["untouched"])
        await grammar_store.seed(lang, _document(lang, phonology=phonology, syntax=syntax))
        before = await _stored_categories(grammar_store, lang)

        result = await update_grammar_category(lang, "phonology", {"notes": ["new note"]})

        assert result["success"] is True
        after = await _stored_categories(grammar_store, lang)
        assert after["phonology"]["notes"] == ["new note"]
        for field in ("description", "examples", "subcategories", "human_verified"):
            assert after["phonology"][field] == before["phonology"][field], field
        assert _is_recent(after["phonology"]["updated_at"])
        assert after["syntax"] == before["syntax"]

    @pytest.mark.asyncio
    async def test_category_missing_from_the_document_is_created(self, grammar_store, lang):
        syntax = _category(description="already here")
        await grammar_store.seed(lang, _document(lang, syntax=syntax))
        before = await _stored_categories(grammar_store, lang)

        result = await update_grammar_category(
            lang, "semantics", {"description": "new category", "examples": ["e"]}
        )

        assert result["success"] is True
        after = await _stored_categories(grammar_store, lang)
        assert after["semantics"]["description"] == "new category"
        assert after["semantics"]["examples"] == ["e"]
        assert _is_recent(after["semantics"]["updated_at"])
        assert after["syntax"] == before["syntax"]

    @pytest.mark.asyncio
    async def test_empty_content_sets_only_updated_at(self, grammar_store, lang):
        phonology = _category(
            description="d", notes=["n"], human_verified=True, updated_at=OLD_TIMESTAMP
        )
        await grammar_store.seed(lang, _document(lang, phonology=phonology))
        before = await _stored_categories(grammar_store, lang)

        result = await update_grammar_category(lang, "phonology", {})

        assert result["success"] is True
        after = await _stored_categories(grammar_store, lang)
        assert _is_recent(after["phonology"]["updated_at"])
        assert {**after["phonology"], "updated_at": None} == {
            **before["phonology"],
            "updated_at": None,
        }

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "content",
        [
            {"description": 99999},
            {"description": "ok", "malicious_field": "injected"},
            {"human_verified": True},
            {"ai_confidence": 0.5},
            {"notes": "not a list"},
            {"notes": [1, 2]},
            {"notes": ["x"] * 51},
            {"examples": ["x"] * 51},
            {"subcategories": [{"name": "x"}] * 31},
            {"subcategories": ["a string, not a dict"]},
            {"description": "x" * 10001},
        ],
        ids=[
            "description-wrong-type",
            "extra-field",
            "human_verified-not-writable",
            "ai_confidence-not-writable",
            "notes-not-a-list",
            "notes-not-strings",
            "notes-over-limit",
            "examples-over-limit",
            "subcategories-over-limit",
            "subcategories-not-dicts",
            "description-over-limit",
        ],
    )
    async def test_invalid_content_is_rejected_and_changes_nothing(
        self, grammar_store, lang, content
    ):
        phonology = _category(description="original", notes=["original"], updated_at=OLD_TIMESTAMP)
        await grammar_store.seed(lang, _document(lang, phonology=phonology))
        before = await grammar_store.read(lang)

        result = await update_grammar_category(lang, "phonology", content)

        assert result["error"]["code"] == "validation_error"
        assert await grammar_store.read(lang) == before

    @pytest.mark.asyncio
    async def test_invalid_content_does_not_create_a_document(self, grammar_store, lang):
        result = await update_grammar_category(lang, "phonology", {"description": 5})

        assert result["error"]["code"] == "validation_error"
        assert await grammar_store.read(lang) is None


class TestConcurrentUpdates:
    """Two updates to different categories of one document must both persist."""

    ROUNDS = 20

    @pytest.mark.asyncio
    async def test_both_updates_persist_every_round(self, grammar_store, lang):
        seeded = _document(
            lang,
            phonology=_category(description="p0"),
            syntax=_category(description="s0"),
        )
        lost = []
        for round_number in range(self.ROUNDS):
            await grammar_store.seed(lang, seeded)

            first, second = await asyncio.gather(
                update_grammar_category(lang, "phonology", {"description": "p1"}),
                update_grammar_category(lang, "syntax", {"description": "s1"}),
            )

            assert first["success"] is True
            assert second["success"] is True
            categories = await _stored_categories(grammar_store, lang)
            if (categories["phonology"]["description"], categories["syntax"]["description"]) != (
                "p1",
                "s1",
            ):
                lost.append(round_number)

        assert lost == [], f"rounds that lost an update: {lost}"
