"""
Behavior tests for the grammar routes.

They were written against the Mongo-backed routes first and run unchanged on the
SQLite-backed ones; the only edit was the one deliberate behavior change
(verifying a plain-string item). Together with ``test_grammar_empty_state.py``
they pin GET of an existing document, plain-string items, category-level verify,
index verify, replace semantics of POST, document creation, language
normalization, the ``category_name`` allowlist on every mutating route, and
concurrent verifies.

Documents are seeded and read back through ``grammar_store`` (see
``tests/conftest.py``), so no test body mentions a database. Timestamps never
compare as strings: stored values carry an offset, and tests convert through
``as_utc`` before comparing.
"""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import ClassVar
from urllib.parse import quote

import pytest
from httpx import AsyncClient

from tests.helpers import as_utc

CATEGORY_NAMES = ["phonology", "morphology", "syntax", "semantics", "discourse"]


@pytest.fixture
def grammar_language() -> str:
    """A language code in stored form; each test has its own empty database."""
    return "test_lang_abcd1234"


# Fixed in the past, so "refreshed" means "close to now" without comparing two
# values written milliseconds apart.
OLD_TIMESTAMP = "2020-01-01T00:00:00+00:00"


def _recent(value: str | datetime) -> bool:
    return abs(datetime.now(UTC) - as_utc(value)) < timedelta(minutes=2)


def _category(**fields) -> dict:
    """A stored category object: the empty shape, overridden by ``fields``."""
    category = {
        "description": "",
        "subcategories": [],
        "notes": [],
        "examples": [],
        "human_verified": False,
    }
    category.update(fields)
    return category


def _document(language_code: str, categories: dict[str, dict]) -> dict:
    """A grammar document holding exactly the given categories."""
    return {
        "language_code": language_code,
        "language_name": "Test Language",
        "grammar_system_name": "Test Language Grammar System",
        "created_at": "2024-01-02T03:04:05+00:00",
        "categories": categories,
        "metadata": {"version": "1.0", "status": "active", "description": "seeded"},
    }


def _full_document(language_code: str, **overrides: dict) -> dict:
    """A document with all five categories empty, except those in ``overrides``."""
    return _document(
        language_code, {name: overrides.get(name, _category()) for name in CATEGORY_NAMES}
    )


def _categories_url(language: str) -> str:
    return f"/api/grammar/{language}/categories"


def _verify_url(language: str, category: str, kind: str | None = None, index: int = 0) -> str:
    """URL of one verify route; ``kind`` is None for the category-level toggle."""
    base = f"/api/grammar/{language}/categories/{category}"
    return f"{base}/verify" if kind is None else f"{base}/{kind}/{index}/verify"


# Item kind -> the category field it lives in, for the three index-verify routes.
ITEM_KINDS = ["subcategories", "notes", "examples"]

RICH_ITEMS = {
    "subcategories": [
        {"name": "tone", "content": "two tones", "examples": [], "human_verified": False},
        {"name": "stress", "content": "initial", "examples": [], "human_verified": False},
    ],
    "notes": [
        {"text": "first note", "human_verified": False},
        {"text": "second note", "human_verified": False},
    ],
    "examples": [
        {"source_text": "a b", "english": "x", "analysis": "y", "human_verified": False},
        {"source_text": "c d", "english": "z", "analysis": "w", "human_verified": False},
    ],
}

PLAIN_STRING_ITEMS = {
    "subcategories": ["plain subcategory"],
    "notes": ["plain note"],
    "examples": ["plain example"],
}

# What verifying a plain string leaves in its place, by item kind.
UPGRADED_ITEMS = {
    "subcategories": lambda text, verified: {
        "name": text,
        "content": "",
        "examples": [],
        "human_verified": verified,
    },
    "notes": lambda text, verified: {"text": text, "human_verified": verified},
    "examples": lambda text, verified: {
        "source_text": text,
        "english": "",
        "analysis": "",
        "human_verified": verified,
    },
}


class TestGetExistingDocument:
    """GET /api/grammar/{language}/categories when a document exists."""

    @pytest.mark.asyncio
    async def test_returns_five_categories_in_order_with_defaults(
        self, sqlite_client: AsyncClient, grammar_store, grammar_language: str
    ):
        """Stored fields come back; a category the document lacks gets the defaults."""
        stored_phonology = _category(
            description="Five vowels",
            notes=[{"text": "n", "human_verified": True}],
            human_verified=True,
            ai_confidence=0.75,
            updated_at="2024-05-06T07:08:09+00:00",
        )
        await grammar_store.seed(
            grammar_language, _document(grammar_language, {"phonology": stored_phonology})
        )

        response = await sqlite_client.get(_categories_url(grammar_language))

        assert response.status_code == 200
        data = response.json()
        assert data["language_code"] == grammar_language
        assert data["count"] == 5
        assert [c["name"] for c in data["categories"]] == CATEGORY_NAMES

        phonology, morphology = data["categories"][0], data["categories"][1]
        assert phonology["description"] == "Five vowels"
        assert phonology["notes"] == [{"text": "n", "human_verified": True}]
        assert phonology["human_verified"] is True
        assert phonology["ai_confidence"] == 0.75
        assert as_utc(phonology["updated_at"]) == datetime(2024, 5, 6, 7, 8, 9, tzinfo=UTC)

        assert morphology["description"] == ""
        assert morphology["subcategories"] == []
        assert morphology["notes"] == []
        assert morphology["examples"] == []
        assert morphology["human_verified"] is False
        assert morphology["ai_confidence"] is None
        assert morphology["updated_at"] is None

    @pytest.mark.asyncio
    async def test_plain_string_items_are_returned_verbatim(
        self, sqlite_client: AsyncClient, grammar_store, grammar_language: str
    ):
        """Legacy plain strings (and what the MCP tool writes) are not wrapped on read."""
        await grammar_store.seed(
            grammar_language,
            _full_document(grammar_language, phonology=_category(**PLAIN_STRING_ITEMS)),
        )

        response = await sqlite_client.get(_categories_url(grammar_language))

        phonology = response.json()["categories"][0]
        assert phonology["subcategories"] == ["plain subcategory"]
        assert phonology["notes"] == ["plain note"]
        assert phonology["examples"] == ["plain example"]

    @pytest.mark.asyncio
    async def test_language_variants_reach_the_same_document(
        self, sqlite_client: AsyncClient, grammar_store, grammar_language: str
    ):
        """Case, spaces and hyphens fold to the stored code, which the response reports."""
        await grammar_store.seed(
            grammar_language,
            _full_document(grammar_language, phonology=_category(description="found")),
        )
        variants = [
            grammar_language.upper(),
            grammar_language.replace("_", "-"),
            grammar_language.replace("_", " "),
        ]

        for variant in variants:
            response = await sqlite_client.get(_categories_url(variant))
            assert response.status_code == 200, variant
            data = response.json()
            assert data["language_code"] == grammar_language
            assert data["categories"][0]["description"] == "found"


class TestUpdateCategory:
    """POST /api/grammar/{language}/categories/{category_name}."""

    @pytest.mark.asyncio
    async def test_replaces_arrays_marks_verified_and_leaves_other_categories(
        self, sqlite_client: AsyncClient, grammar_store, grammar_language: str
    ):
        original = _full_document(
            grammar_language,
            phonology=_category(
                description="kept description",
                notes=[{"text": "old 1", "human_verified": True}, "old plain"],
                subcategories=RICH_ITEMS["subcategories"],
                examples=RICH_ITEMS["examples"],
            ),
            syntax=_category(description="other category", notes=["untouched"]),
        )
        await grammar_store.seed(grammar_language, original)
        before = await grammar_store.read(grammar_language)

        response = await sqlite_client.post(
            _categories_url(grammar_language) + "/phonology",
            json={
                "notes": [{"text": "new", "human_verified": True, "ignored_field": 1}],
                "subcategories": [],
                "examples": [{"source_text": "s", "english": "e", "analysis": "a"}],
            },
        )

        assert response.status_code == 200
        assert response.json() == {
            "success": True,
            "category_name": "phonology",
            "language_code": grammar_language,
            "action": "updated",
        }
        after = await grammar_store.read(grammar_language)
        phonology = after["categories"]["phonology"]
        # Items are stored in rich form, extra fields dropped.
        assert phonology["notes"] == [{"text": "new", "human_verified": True}]
        assert phonology["subcategories"] == []
        assert phonology["examples"] == [
            {"source_text": "s", "english": "e", "analysis": "a", "human_verified": False}
        ]
        assert phonology["human_verified"] is True
        assert _recent(phonology["updated_at"])
        # Fields the route does not write survive.
        assert phonology["description"] == "kept description"
        # Everything outside the posted category, and the document fields, are unchanged.
        for name in CATEGORY_NAMES[1:]:
            assert after["categories"][name] == before["categories"][name], name
        assert after["created_at"] == before["created_at"]
        assert after["metadata"] == before["metadata"]

    @pytest.mark.asyncio
    async def test_second_post_with_fewer_items_leaves_fewer(
        self, sqlite_client: AsyncClient, grammar_store, grammar_language: str
    ):
        url = _categories_url(grammar_language) + "/morphology"
        notes = [{"text": f"n{i}"} for i in range(3)]
        assert (await sqlite_client.post(url, json={"notes": notes})).status_code == 200
        assert (await sqlite_client.post(url, json={"notes": notes[:1]})).status_code == 200

        stored = await grammar_store.read(grammar_language)
        assert stored["categories"]["morphology"]["notes"] == [
            {"text": "n0", "human_verified": False}
        ]
        # The route does not delete the arrays it was not given, it replaces them with empties.
        assert stored["categories"]["morphology"]["subcategories"] == []

    @pytest.mark.asyncio
    async def test_new_language_creates_the_document(
        self, sqlite_client: AsyncClient, grammar_store, grammar_language: str
    ):
        assert await grammar_store.read(grammar_language) is None

        response = await sqlite_client.post(
            _categories_url(grammar_language) + "/syntax",
            json={"notes": [{"text": "word order"}]},
        )

        assert response.status_code == 200
        stored = await grammar_store.read(grammar_language)
        title = grammar_language.replace("_", " ").title()
        assert stored["language_code"] == grammar_language
        assert stored["language_name"] == title
        assert stored["grammar_system_name"] == f"{title} Grammar System"
        assert stored["metadata"] == {
            "version": "1.0",
            "status": "active",
            "description": f"Grammar system for {grammar_language}",
        }
        assert _recent(stored["created_at"])
        assert list(stored["categories"]) == CATEGORY_NAMES
        for name in CATEGORY_NAMES:
            category = stored["categories"][name]
            assert category["human_verified"] is (name == "syntax"), name
            if name != "syntax":
                assert category["notes"] == []
                assert category["description"] == ""
        assert stored["categories"]["syntax"]["notes"] == [
            {"text": "word order", "human_verified": False}
        ]
        assert _recent(stored["categories"]["syntax"]["updated_at"])

    @pytest.mark.asyncio
    async def test_language_variants_write_to_one_document(
        self, sqlite_client: AsyncClient, grammar_store, grammar_language: str
    ):
        first = grammar_language.upper().replace("_", "-")
        second = grammar_language.replace("_", " ")

        r1 = await sqlite_client.post(
            _categories_url(first) + "/phonology", json={"notes": [{"text": "one"}]}
        )
        r2 = await sqlite_client.post(
            _categories_url(second) + "/syntax", json={"notes": [{"text": "two"}]}
        )

        assert r1.json()["language_code"] == grammar_language
        assert r2.json()["language_code"] == grammar_language
        stored = await grammar_store.read(grammar_language)
        assert stored["categories"]["phonology"]["notes"][0]["text"] == "one"
        assert stored["categories"]["syntax"]["notes"][0]["text"] == "two"


class TestVerifyCategory:
    """PATCH /api/grammar/{language}/categories/{category_name}/verify."""

    @pytest.mark.asyncio
    async def test_toggles_on_and_off(
        self, sqlite_client: AsyncClient, grammar_store, grammar_language: str
    ):
        await grammar_store.seed(grammar_language, _full_document(grammar_language))
        url = _verify_url(grammar_language, "semantics")

        on = await sqlite_client.patch(url, json={"human_verified": True})
        assert on.status_code == 200
        assert on.json() == {
            "success": True,
            "category_name": "semantics",
            "language_code": grammar_language,
            "human_verified": True,
        }
        assert (await grammar_store.read(grammar_language))["categories"]["semantics"][
            "human_verified"
        ] is True

        off = await sqlite_client.patch(url, json={"human_verified": False})
        assert off.status_code == 200
        stored = await grammar_store.read(grammar_language)
        assert stored["categories"]["semantics"]["human_verified"] is False
        # Only the toggled category changed.
        assert stored["categories"]["phonology"]["human_verified"] is False

    @pytest.mark.asyncio
    async def test_missing_document_is_404(self, sqlite_client: AsyncClient, grammar_language: str):
        response = await sqlite_client.patch(
            _verify_url(grammar_language, "phonology"), json={"human_verified": True}
        )
        assert response.status_code == 404

    @pytest.mark.asyncio
    @pytest.mark.parametrize("stored_category", ["absent", "empty_dict"])
    async def test_absent_or_empty_category_is_404(
        self, sqlite_client: AsyncClient, grammar_store, grammar_language: str, stored_category
    ):
        """The handlers test truthiness, so an empty dict counts as missing."""
        categories = {"syntax": _category()}
        if stored_category == "empty_dict":
            categories["phonology"] = {}
        await grammar_store.seed(grammar_language, _document(grammar_language, categories))

        response = await sqlite_client.patch(
            _verify_url(grammar_language, "phonology"), json={"human_verified": True}
        )

        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_invalid_category_is_400_even_without_a_document(
        self, sqlite_client: AsyncClient, grammar_language: str
    ):
        response = await sqlite_client.patch(
            _verify_url(grammar_language, "bogus"), json={"human_verified": True}
        )
        assert response.status_code == 400


class TestVerifyIndexedItem:
    """PATCH .../{subcategories|notes|examples}/{index}/verify."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("kind", ITEM_KINDS)
    async def test_verifies_one_item_and_leaves_siblings(
        self, sqlite_client: AsyncClient, grammar_store, grammar_language: str, kind: str
    ):
        phonology = _category(**RICH_ITEMS)
        other = _category(description="other", notes=["untouched"])
        await grammar_store.seed(
            grammar_language,
            _full_document(grammar_language, phonology=phonology, syntax=other),
        )
        before = await grammar_store.read(grammar_language)

        response = await sqlite_client.patch(
            _verify_url(grammar_language, "phonology", kind, 1), json={"human_verified": True}
        )

        assert response.status_code == 200
        body = response.json()
        assert body["success"] is True
        assert body["category_name"] == "phonology"
        assert body["language_code"] == grammar_language
        assert body["human_verified"] is True
        assert body[{"subcategories": "subcategory_index"}.get(kind, f"{kind[:-1]}_index")] == 1
        if kind == "subcategories":
            assert body["subcategory_name"] == "stress"

        after = await grammar_store.read(grammar_language)
        items = after["categories"]["phonology"][kind]
        assert items[1]["human_verified"] is True
        # The verified item differs from before only in the flag.
        assert {**items[1], "human_verified": False} == before["categories"]["phonology"][kind][1]
        assert items[0] == before["categories"]["phonology"][kind][0]
        assert after["categories"]["syntax"] == before["categories"]["syntax"]
        # Item verification does not flip the category-level flag.
        assert after["categories"]["phonology"]["human_verified"] is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize("kind", [None, *ITEM_KINDS])
    async def test_refreshes_the_category_updated_at(
        self, sqlite_client: AsyncClient, grammar_store, grammar_language: str, kind
    ):
        phonology = _category(**RICH_ITEMS, updated_at=OLD_TIMESTAMP)
        await grammar_store.seed(
            grammar_language, _full_document(grammar_language, phonology=phonology)
        )

        response = await sqlite_client.patch(
            _verify_url(grammar_language, "phonology", kind, 0), json={"human_verified": True}
        )

        assert response.status_code == 200
        stored = await grammar_store.read(grammar_language)
        assert _recent(stored["categories"]["phonology"]["updated_at"])

    @pytest.mark.asyncio
    @pytest.mark.parametrize("kind", ITEM_KINDS)
    async def test_index_out_of_range_is_400(
        self, sqlite_client: AsyncClient, grammar_store, grammar_language: str, kind: str
    ):
        phonology = _category(**{kind: RICH_ITEMS[kind][:1]})
        await grammar_store.seed(
            grammar_language, _full_document(grammar_language, phonology=phonology)
        )
        before = await grammar_store.read(grammar_language)

        # One past the end of a one-item array, and any index into an empty one.
        past_end = await sqlite_client.patch(
            _verify_url(grammar_language, "phonology", kind, 1), json={"human_verified": True}
        )
        empty = await sqlite_client.patch(
            _verify_url(grammar_language, "morphology", kind, 0), json={"human_verified": True}
        )

        assert past_end.status_code == 400
        assert empty.status_code == 400
        assert await grammar_store.read(grammar_language) == before

    @pytest.mark.asyncio
    @pytest.mark.parametrize("kind", ITEM_KINDS)
    async def test_negative_index_is_422(
        self, sqlite_client: AsyncClient, grammar_language: str, kind: str
    ):
        response = await sqlite_client.patch(
            f"/api/grammar/{grammar_language}/categories/phonology/{kind}/-1/verify",
            json={"human_verified": True},
        )
        assert response.status_code == 422

    @pytest.mark.asyncio
    @pytest.mark.parametrize("kind", ITEM_KINDS)
    async def test_missing_document_is_404(
        self, sqlite_client: AsyncClient, grammar_language: str, kind: str
    ):
        response = await sqlite_client.patch(
            _verify_url(grammar_language, "phonology", kind, 0), json={"human_verified": True}
        )
        assert response.status_code == 404

    @pytest.mark.asyncio
    @pytest.mark.parametrize("kind", ITEM_KINDS)
    @pytest.mark.parametrize("stored_category", ["absent", "empty_dict"])
    async def test_absent_or_empty_category_is_404(
        self,
        sqlite_client: AsyncClient,
        grammar_store,
        grammar_language: str,
        kind,
        stored_category,
    ):
        categories = {"syntax": _category(**RICH_ITEMS)}
        if stored_category == "empty_dict":
            categories["phonology"] = {}
        await grammar_store.seed(grammar_language, _document(grammar_language, categories))

        response = await sqlite_client.patch(
            _verify_url(grammar_language, "phonology", kind, 0), json={"human_verified": True}
        )

        assert response.status_code == 404

    @pytest.mark.asyncio
    @pytest.mark.parametrize("kind", ITEM_KINDS)
    @pytest.mark.parametrize("verified", [True, False])
    async def test_plain_string_item_is_upgraded_to_the_rich_shape(
        self, sqlite_client: AsyncClient, grammar_store, grammar_language: str, kind: str, verified
    ):
        """
        A plain string (what the MCP tool writes) cannot carry a flag, so verifying
        it replaces it with the rich object the viewer shows for it. Its sibling
        stays a string, and the other categories are untouched.
        """
        phonology = _category(
            **{kind: [PLAIN_STRING_ITEMS[kind][0], "second plain item"]}, updated_at=OLD_TIMESTAMP
        )
        syntax = _category(notes=["untouched"])
        await grammar_store.seed(
            grammar_language, _full_document(grammar_language, phonology=phonology, syntax=syntax)
        )
        before = await grammar_store.read(grammar_language)

        response = await sqlite_client.patch(
            _verify_url(grammar_language, "phonology", kind, 0), json={"human_verified": verified}
        )

        assert response.status_code == 200
        if kind == "subcategories":
            assert response.json()["subcategory_name"] == "plain subcategory"
        after = await grammar_store.read(grammar_language)
        items = after["categories"]["phonology"][kind]
        assert items == [
            UPGRADED_ITEMS[kind](PLAIN_STRING_ITEMS[kind][0], verified),
            "second plain item",
        ]
        assert _recent(after["categories"]["phonology"]["updated_at"])
        assert after["categories"]["syntax"] == before["categories"]["syntax"]


def _mutating_requests(language: str, category: str) -> dict[str, tuple[str, str, dict]]:
    """Every route that takes a ``category_name``: id -> (method, url, body)."""
    verify_body = {"human_verified": True}
    return {
        "post_category": ("POST", f"/api/grammar/{language}/categories/{category}", {}),
        "verify_category": ("PATCH", _verify_url(language, category), verify_body),
        "verify_subcategory": (
            "PATCH",
            _verify_url(language, category, "subcategories", 0),
            verify_body,
        ),
        "verify_note": ("PATCH", _verify_url(language, category, "notes", 0), verify_body),
        "verify_example": ("PATCH", _verify_url(language, category, "examples", 0), verify_body),
    }


class TestCategoryAllowlist:
    """Every mutating route rejects a category name outside the five, before any write."""

    BAD_NAMES: ClassVar[list[str]] = ["phonology.notes", 'a"]', "$set", "phonology[0]"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("route", list(_mutating_requests("x", "y")))
    @pytest.mark.parametrize("bad_name", BAD_NAMES)
    async def test_invalid_category_name_is_400_and_changes_nothing(
        self, sqlite_client: AsyncClient, grammar_store, grammar_language: str, route, bad_name
    ):
        await grammar_store.seed(
            grammar_language,
            _full_document(grammar_language, phonology=_category(**RICH_ITEMS)),
        )
        before = await grammar_store.read(grammar_language)
        method, url, body = _mutating_requests(grammar_language, quote(bad_name, safe=""))[route]

        response = await sqlite_client.request(method, url, json=body)

        assert response.status_code == 400
        assert await grammar_store.read(grammar_language) == before

    @pytest.mark.asyncio
    @pytest.mark.parametrize("route", list(_mutating_requests("x", "y")))
    @pytest.mark.parametrize("bad_name", BAD_NAMES)
    async def test_invalid_category_name_creates_no_document(
        self, sqlite_client: AsyncClient, grammar_store, grammar_language: str, route, bad_name
    ):
        method, url, body = _mutating_requests(grammar_language, quote(bad_name, safe=""))[route]

        response = await sqlite_client.request(method, url, json=body)

        assert response.status_code == 400
        assert await grammar_store.read(grammar_language) is None


class TestConcurrentVerifies:
    """Two verifies of different categories at once must both persist."""

    ROUNDS = 20

    @pytest.mark.asyncio
    async def test_both_updates_persist_every_round(
        self, sqlite_client: AsyncClient, grammar_store, grammar_language: str
    ):
        seeded = _full_document(
            grammar_language,
            phonology=_category(notes=[{"text": "n", "human_verified": False}]),
            syntax=_category(),
        )
        lost = []
        for round_number in range(self.ROUNDS):
            await grammar_store.seed(grammar_language, seeded)

            note, category = await asyncio.gather(
                sqlite_client.patch(
                    _verify_url(grammar_language, "phonology", "notes", 0),
                    json={"human_verified": True},
                ),
                sqlite_client.patch(
                    _verify_url(grammar_language, "syntax"), json={"human_verified": True}
                ),
            )

            assert note.status_code == 200
            assert category.status_code == 200
            stored = (await grammar_store.read(grammar_language))["categories"]
            if not (
                stored["phonology"]["notes"][0]["human_verified"]
                and stored["syntax"]["human_verified"]
            ):
                lost.append(round_number)

        assert lost == [], f"rounds that lost an update: {lost}"
