# tests/unit/routes/test_correction_log.py
"""
Tests for POST/GET/PUT /api/correction-log/{language}.

Verifies:
- POST appends an entry for each content_type and returns 201
- POST with invalid content_type → 400
- POST with missing required fields → 422
- GET returns empty list (not 404) when no entries exist
- GET filter by content_type returns only matching entries
- GET pagination returns correct slice
- GET with invalid filter content_type → 400
- PUT updates what_was_wrong; all other fields unchanged
- PUT with extra body fields — only what_was_wrong changes
- PUT with unknown log_id → 404
"""

import uuid

import pytest
from httpx import AsyncClient

from tests.helpers import as_utc

# === Language fixtures ===
#
# Each test runs against its own empty database file, so fixed codes are enough.


@pytest.fixture
def log_language() -> str:
    return "test_log_lang"


@pytest.fixture
def other_log_language() -> str:
    return "test_log_other"


# === Payloads for each content_type ===

BIBLE_ENTRY = {
    "content_type": "bible_verse",
    "content_reference": {"book_code": "genesis", "chapter": 1, "verse": 1},
    "original_text": "In the start God made everything",
    "what_was_wrong": "Too colloquial",
    "correction": "In the beginning God created the heavens and the earth",
}

DICTIONARY_ENTRY = {
    "content_type": "dictionary_entry",
    "content_reference": {"word": "light"},
    "original_text": "A visible form of energy",
    "what_was_wrong": "Too technical for target audience",
    "correction": "Brightness that lets us see",
}

GRAMMAR_ENTRY = {
    "content_type": "grammar_category",
    "content_reference": {"category": "phonology"},
    "original_text": "The language has 5 vowels",
    "what_was_wrong": "Missing tone description",
    "correction": "The language has 5 tonal vowels",
}


# === Helper ===


async def _append(client: AsyncClient, lang: str, payload: dict) -> str:
    """POST a correction log entry and return its log_id."""
    resp = await client.post(f"/api/correction-log/{lang}", json=payload)
    assert resp.status_code == 201, f"Setup POST failed: {resp.text}"
    return resp.json()["log_id"]


# === Tests ===


class TestCorrectionLogAppend:
    """POST /api/correction-log/{language} — happy path."""

    @pytest.mark.asyncio
    async def test_append_bible_verse_entry(self, sqlite_client: AsyncClient, log_language: str):
        resp = await sqlite_client.post(f"/api/correction-log/{log_language}", json=BIBLE_ENTRY)
        assert resp.status_code == 201
        data = resp.json()
        assert data["success"] is True
        assert isinstance(data["log_id"], str)
        assert len(data["log_id"]) > 0
        assert data["language_code"] == log_language

    @pytest.mark.asyncio
    async def test_append_dictionary_entry(self, sqlite_client: AsyncClient, log_language: str):
        resp = await sqlite_client.post(
            f"/api/correction-log/{log_language}", json=DICTIONARY_ENTRY
        )
        assert resp.status_code == 201
        assert resp.json()["success"] is True

    @pytest.mark.asyncio
    async def test_append_grammar_category_entry(
        self, sqlite_client: AsyncClient, log_language: str
    ):
        resp = await sqlite_client.post(f"/api/correction-log/{log_language}", json=GRAMMAR_ENTRY)
        assert resp.status_code == 201
        assert resp.json()["success"] is True

    @pytest.mark.asyncio
    async def test_appended_entry_visible_in_get(
        self, sqlite_client: AsyncClient, log_language: str
    ):
        """Entry inserted via POST should appear in GET."""
        log_id = await _append(sqlite_client, log_language, BIBLE_ENTRY)

        resp = await sqlite_client.get(f"/api/correction-log/{log_language}")
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 1
        entry = data["entries"][0]
        assert entry["id"] == log_id
        assert entry["content_type"] == "bible_verse"
        assert entry["original_text"] == BIBLE_ENTRY["original_text"]
        assert entry["correction"] == BIBLE_ENTRY["correction"]


class TestCorrectionLogValidation:
    """POST validation — invalid inputs return correct error codes."""

    @pytest.mark.asyncio
    async def test_invalid_content_type_returns_400(
        self, sqlite_client: AsyncClient, log_language: str
    ):
        """content_type not in the allowed set → 400 from handler (not Pydantic)."""
        payload = {**BIBLE_ENTRY, "content_type": "invalid_type"}
        resp = await sqlite_client.post(f"/api/correction-log/{log_language}", json=payload)
        assert resp.status_code == 400
        assert (
            "invalid_type" in resp.json()["detail"].lower()
            or "invalid" in resp.json()["detail"].lower()
        )

    @pytest.mark.asyncio
    async def test_missing_what_was_wrong_returns_422(
        self, sqlite_client: AsyncClient, log_language: str
    ):
        """Omitting required field what_was_wrong → 422 Pydantic validation error."""
        payload = {k: v for k, v in BIBLE_ENTRY.items() if k != "what_was_wrong"}
        resp = await sqlite_client.post(f"/api/correction-log/{log_language}", json=payload)
        assert resp.status_code == 422

    @pytest.mark.asyncio
    async def test_empty_what_was_wrong_returns_422(
        self, sqlite_client: AsyncClient, log_language: str
    ):
        """Empty string for what_was_wrong violates min_length=1 → 422."""
        payload = {**BIBLE_ENTRY, "what_was_wrong": ""}
        resp = await sqlite_client.post(f"/api/correction-log/{log_language}", json=payload)
        assert resp.status_code == 422

    @pytest.mark.asyncio
    async def test_missing_original_text_returns_422(
        self, sqlite_client: AsyncClient, log_language: str
    ):
        """Omitting required field original_text → 422."""
        payload = {k: v for k, v in BIBLE_ENTRY.items() if k != "original_text"}
        resp = await sqlite_client.post(f"/api/correction-log/{log_language}", json=payload)
        assert resp.status_code == 422

    @pytest.mark.asyncio
    async def test_missing_correction_returns_422(
        self, sqlite_client: AsyncClient, log_language: str
    ):
        """Omitting required field correction → 422."""
        payload = {k: v for k, v in BIBLE_ENTRY.items() if k != "correction"}
        resp = await sqlite_client.post(f"/api/correction-log/{log_language}", json=payload)
        assert resp.status_code == 422, f"Expected 422, got {resp.status_code}: {resp.text}"

    @pytest.mark.asyncio
    async def test_empty_correction_returns_422(
        self, sqlite_client: AsyncClient, log_language: str
    ):
        """Empty string for correction violates min_length=1 → 422."""
        payload = {**BIBLE_ENTRY, "correction": ""}
        resp = await sqlite_client.post(f"/api/correction-log/{log_language}", json=payload)
        assert resp.status_code == 422, f"Expected 422, got {resp.status_code}: {resp.text}"

    @pytest.mark.asyncio
    async def test_missing_content_reference_returns_422(
        self, sqlite_client: AsyncClient, log_language: str
    ):
        """Omitting required field content_reference → 422."""
        payload = {k: v for k, v in BIBLE_ENTRY.items() if k != "content_reference"}
        resp = await sqlite_client.post(f"/api/correction-log/{log_language}", json=payload)
        assert resp.status_code == 422, f"Expected 422, got {resp.status_code}: {resp.text}"


class TestCorrectionLogGet:
    """GET /api/correction-log/{language}."""

    @pytest.mark.asyncio
    async def test_get_empty_language_returns_200(
        self, sqlite_client: AsyncClient, log_language: str
    ):
        """Language with no entries returns 200 with empty list, not 404."""
        resp = await sqlite_client.get(f"/api/correction-log/{log_language}")
        assert resp.status_code == 200
        data = resp.json()
        assert data["language_code"] == log_language
        assert data["entries"] == []
        assert data["total"] == 0

    @pytest.mark.asyncio
    async def test_filter_by_content_type_bible(
        self, sqlite_client: AsyncClient, log_language: str
    ):
        """Filter by content_type returns only matching entries."""
        await _append(sqlite_client, log_language, BIBLE_ENTRY)
        await _append(sqlite_client, log_language, DICTIONARY_ENTRY)
        await _append(sqlite_client, log_language, GRAMMAR_ENTRY)

        resp = await sqlite_client.get(
            f"/api/correction-log/{log_language}", params={"content_type": "bible_verse"}
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 1
        assert all(e["content_type"] == "bible_verse" for e in data["entries"])

    @pytest.mark.asyncio
    async def test_filter_by_content_type_dictionary(
        self, sqlite_client: AsyncClient, log_language: str
    ):
        await _append(sqlite_client, log_language, BIBLE_ENTRY)
        await _append(sqlite_client, log_language, DICTIONARY_ENTRY)

        resp = await sqlite_client.get(
            f"/api/correction-log/{log_language}", params={"content_type": "dictionary_entry"}
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 1
        assert data["entries"][0]["content_type"] == "dictionary_entry"

    @pytest.mark.asyncio
    async def test_filter_by_content_type_grammar(
        self, sqlite_client: AsyncClient, log_language: str
    ):
        await _append(sqlite_client, log_language, GRAMMAR_ENTRY)
        await _append(sqlite_client, log_language, BIBLE_ENTRY)

        resp = await sqlite_client.get(
            f"/api/correction-log/{log_language}", params={"content_type": "grammar_category"}
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 1
        assert data["entries"][0]["content_type"] == "grammar_category"

    @pytest.mark.asyncio
    async def test_pagination_page_2(self, sqlite_client: AsyncClient, log_language: str):
        """Page 2 with page_size=2 returns the third entry."""
        for i in range(3):
            payload = {
                **BIBLE_ENTRY,
                "original_text": f"Original {i}",
                "correction": f"Corrected {i}",
            }
            await _append(sqlite_client, log_language, payload)

        resp = await sqlite_client.get(
            f"/api/correction-log/{log_language}", params={"page": 2, "page_size": 2}
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 3
        assert data["page"] == 2
        assert data["page_size"] == 2
        assert len(data["entries"]) == 1  # 3 total, 2 per page → page 2 has 1

    @pytest.mark.asyncio
    async def test_invalid_filter_content_type_returns_400(
        self, sqlite_client: AsyncClient, log_language: str
    ):
        """GET with invalid content_type filter → 400."""
        resp = await sqlite_client.get(
            f"/api/correction-log/{log_language}", params={"content_type": "not_a_real_type"}
        )
        assert resp.status_code == 400

    @pytest.mark.asyncio
    async def test_entries_returned_newest_first(
        self, sqlite_client: AsyncClient, log_language: str
    ):
        """GET should return entries sorted by created_at DESC, with _id tiebreaker."""
        # POST 3 entries with distinct original_text
        for i in range(3):
            payload = {**BIBLE_ENTRY, "original_text": f"Original {i}"}
            await _append(sqlite_client, log_language, payload)

        resp = await sqlite_client.get(f"/api/correction-log/{log_language}")
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 3
        entries = data["entries"]
        assert len(entries) == 3, f"Expected 3 entries, got {len(entries)}"
        # Newest (last appended) should be first
        assert entries[0]["original_text"] == "Original 2", (
            f"Expected 'Original 2', got {entries[0]['original_text']!r}"
        )


class TestCorrectionLogUpdate:
    """PUT /api/correction-log/{language}/{log_id}."""

    @pytest.mark.asyncio
    async def test_put_updates_what_was_wrong(self, sqlite_client: AsyncClient, log_language: str):
        """PUT should update what_was_wrong and return success."""
        log_id = await _append(sqlite_client, log_language, BIBLE_ENTRY)

        resp = await sqlite_client.put(
            f"/api/correction-log/{log_language}/{log_id}",
            json={"what_was_wrong": "Updated explanation"},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert data["log_id"] == log_id

        # Verify via GET
        get = await sqlite_client.get(f"/api/correction-log/{log_language}")
        entry = next(e for e in get.json()["entries"] if e["id"] == log_id)
        assert entry["what_was_wrong"] == "Updated explanation"

    @pytest.mark.asyncio
    async def test_put_does_not_change_other_fields(
        self, sqlite_client: AsyncClient, log_language: str
    ):
        """PUT must not mutate original_text, correction, content_type, or content_reference."""
        log_id = await _append(sqlite_client, log_language, BIBLE_ENTRY)

        await sqlite_client.put(
            f"/api/correction-log/{log_language}/{log_id}",
            json={"what_was_wrong": "New explanation"},
        )

        get = await sqlite_client.get(f"/api/correction-log/{log_language}")
        entry = next(e for e in get.json()["entries"] if e["id"] == log_id)

        assert entry["original_text"] == BIBLE_ENTRY["original_text"]
        assert entry["correction"] == BIBLE_ENTRY["correction"]
        assert entry["content_type"] == BIBLE_ENTRY["content_type"]
        assert entry["content_reference"] == BIBLE_ENTRY["content_reference"]

    @pytest.mark.asyncio
    async def test_put_extra_body_fields_ignored(
        self, sqlite_client: AsyncClient, log_language: str
    ):
        """Extra fields in PUT body (e.g., correction) are ignored — only what_was_wrong changes."""
        log_id = await _append(sqlite_client, log_language, BIBLE_ENTRY)

        resp = await sqlite_client.put(
            f"/api/correction-log/{log_language}/{log_id}",
            json={
                "what_was_wrong": "Legit update",
                "correction": "Should be ignored",
                "original_text": "Should be ignored too",
            },
        )
        assert resp.status_code == 200

        get = await sqlite_client.get(f"/api/correction-log/{log_language}")
        entry = next(e for e in get.json()["entries"] if e["id"] == log_id)

        assert entry["what_was_wrong"] == "Legit update"
        assert entry["correction"] == BIBLE_ENTRY["correction"]
        assert entry["original_text"] == BIBLE_ENTRY["original_text"]

    @pytest.mark.asyncio
    async def test_put_unknown_log_id_returns_404(
        self, sqlite_client: AsyncClient, log_language: str
    ):
        """PUT with a well-formed id that no entry has → 404."""
        fake_id = str(uuid.uuid4())
        resp = await sqlite_client.put(
            f"/api/correction-log/{log_language}/{fake_id}",
            json={"what_was_wrong": "Should not work"},
        )
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_put_invalid_objectid_returns_404(
        self, sqlite_client: AsyncClient, log_language: str
    ):
        """PUT with an id that matches no row, in any format → 404 (not 500)."""
        resp = await sqlite_client.put(
            f"/api/correction-log/{log_language}/not-a-valid-objectid",
            json={"what_was_wrong": "Should not work"},
        )
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_put_allows_empty_what_was_wrong(
        self, sqlite_client: AsyncClient, log_language: str
    ):
        """PUT allows clearing the explanation (empty string is valid for updates)."""
        log_id = await _append(sqlite_client, log_language, BIBLE_ENTRY)

        resp = await sqlite_client.put(
            f"/api/correction-log/{log_language}/{log_id}", json={"what_was_wrong": ""}
        )
        assert resp.status_code == 200

        get = await sqlite_client.get(f"/api/correction-log/{log_language}")
        entry = next(e for e in get.json()["entries"] if e["id"] == log_id)
        assert entry["what_was_wrong"] == ""


class TestCorrectionLogLanguageIsolation:
    """Entries and totals belong to one language."""

    @pytest.mark.asyncio
    async def test_get_and_total_are_per_language(
        self, sqlite_client: AsyncClient, log_language: str, other_log_language: str
    ):
        await _append(sqlite_client, log_language, BIBLE_ENTRY)
        await _append(sqlite_client, log_language, DICTIONARY_ENTRY)
        await _append(sqlite_client, other_log_language, GRAMMAR_ENTRY)

        first = (await sqlite_client.get(f"/api/correction-log/{log_language}")).json()
        second = (await sqlite_client.get(f"/api/correction-log/{other_log_language}")).json()

        assert first["total"] == 2
        assert {e["content_type"] for e in first["entries"]} == {"bible_verse", "dictionary_entry"}
        assert second["total"] == 1
        assert [e["content_type"] for e in second["entries"]] == ["grammar_category"]

    @pytest.mark.asyncio
    async def test_put_with_another_languages_code_is_404_and_changes_nothing(
        self, sqlite_client: AsyncClient, log_language: str, other_log_language: str
    ):
        log_id = await _append(sqlite_client, log_language, BIBLE_ENTRY)

        resp = await sqlite_client.put(
            f"/api/correction-log/{other_log_language}/{log_id}",
            json={"what_was_wrong": "Wrong language"},
        )

        assert resp.status_code == 404
        entries = (await sqlite_client.get(f"/api/correction-log/{log_language}")).json()["entries"]
        assert entries[0]["what_was_wrong"] == BIBLE_ENTRY["what_was_wrong"]


class TestCorrectionLogPaginationEdges:
    """GET paging beyond the data, filters and bounds."""

    @pytest.mark.asyncio
    async def test_page_beyond_the_last_is_empty_with_the_right_total(
        self, sqlite_client: AsyncClient, log_language: str
    ):
        for _ in range(3):
            await _append(sqlite_client, log_language, BIBLE_ENTRY)

        resp = await sqlite_client.get(
            f"/api/correction-log/{log_language}", params={"page": 5, "page_size": 2}
        )

        assert resp.status_code == 200
        data = resp.json()
        assert data["entries"] == []
        assert data["total"] == 3
        assert data["page"] == 5
        assert data["page_size"] == 2

    @pytest.mark.asyncio
    async def test_total_honors_the_content_type_filter(
        self, sqlite_client: AsyncClient, log_language: str
    ):
        await _append(sqlite_client, log_language, BIBLE_ENTRY)
        await _append(sqlite_client, log_language, BIBLE_ENTRY)
        await _append(sqlite_client, log_language, DICTIONARY_ENTRY)

        bible = await sqlite_client.get(
            f"/api/correction-log/{log_language}",
            params={"content_type": "bible_verse", "page_size": 1},
        )

        data = bible.json()
        assert data["total"] == 2
        assert len(data["entries"]) == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("params", [{"page": 0}, {"page_size": 0}, {"page_size": 101}], ids=str)
    async def test_out_of_bounds_paging_is_422(
        self, sqlite_client: AsyncClient, log_language: str, params: dict
    ):
        resp = await sqlite_client.get(f"/api/correction-log/{log_language}", params=params)
        assert resp.status_code == 422


class TestCorrectionLogRoundTrips:
    """Stored values come back as written."""

    @pytest.mark.asyncio
    async def test_content_reference_round_trips_nested_values(
        self, sqlite_client: AsyncClient, log_language: str
    ):
        reference = {
            "book_code": "genesis",
            "range": [1, 2, {"verse": None, "tags": ["a", "b"]}],
            "note": "Žäő 你好 \U0001f642",
            "missing": None,
            "nested": {"deep": {"deeper": [True, False, 1.5]}},
        }
        await _append(sqlite_client, log_language, {**BIBLE_ENTRY, "content_reference": reference})

        entries = (await sqlite_client.get(f"/api/correction-log/{log_language}")).json()["entries"]

        assert entries[0]["content_reference"] == reference

    @pytest.mark.asyncio
    async def test_put_twice_with_the_same_value_succeeds_both_times(
        self, sqlite_client: AsyncClient, log_language: str
    ):
        """404 depends on a matching entry, not on whether the value changed."""
        log_id = await _append(sqlite_client, log_language, BIBLE_ENTRY)
        url = f"/api/correction-log/{log_language}/{log_id}"

        first = await sqlite_client.put(url, json={"what_was_wrong": "Same text"})
        second = await sqlite_client.put(url, json={"what_was_wrong": "Same text"})

        assert first.status_code == 200
        assert second.status_code == 200

    @pytest.mark.asyncio
    async def test_created_at_is_parseable_and_never_decreases_across_appends(
        self, sqlite_client: AsyncClient, log_language: str
    ):
        for index in range(4):
            await _append(
                sqlite_client, log_language, {**BIBLE_ENTRY, "original_text": f"entry {index}"}
            )

        entries = (await sqlite_client.get(f"/api/correction-log/{log_language}")).json()["entries"]

        # Newest first, so the sequence of instants must not increase down the list.
        instants = [as_utc(entry["created_at"]) for entry in entries]
        assert [e["original_text"] for e in entries] == [f"entry {i}" for i in (3, 2, 1, 0)]
        assert instants == sorted(instants, reverse=True)

    @pytest.mark.asyncio
    async def test_put_text_that_looks_like_json_is_stored_as_text(
        self, sqlite_client: AsyncClient, log_language: str
    ):
        """What the translator typed comes back exactly, even when it parses as JSON."""
        log_id = await _append(sqlite_client, log_language, BIBLE_ENTRY)
        looks_like_json = '{"a": [1, 2], "b": null}'

        resp = await sqlite_client.put(
            f"/api/correction-log/{log_language}/{log_id}",
            json={"what_was_wrong": looks_like_json},
        )

        assert resp.status_code == 200
        entries = (await sqlite_client.get(f"/api/correction-log/{log_language}")).json()["entries"]
        assert entries[0]["what_was_wrong"] == looks_like_json


class TestCorrectionLogLanguageNormalization:
    """Case, spaces and hyphens fold to one stored code on all three routes."""

    @pytest.mark.asyncio
    async def test_variants_reach_the_same_entries(
        self, sqlite_client: AsyncClient, log_language: str
    ):
        post_variant = log_language.upper().replace("_", "-")
        get_variant = log_language.replace("_", " ")
        put_variant = log_language.upper()

        posted = await sqlite_client.post(f"/api/correction-log/{post_variant}", json=BIBLE_ENTRY)
        assert posted.status_code == 201
        assert posted.json()["language_code"] == log_language
        log_id = posted.json()["log_id"]

        listed = await sqlite_client.get(f"/api/correction-log/{get_variant}")
        assert listed.json()["language_code"] == log_language
        assert [e["id"] for e in listed.json()["entries"]] == [log_id]

        put = await sqlite_client.put(
            f"/api/correction-log/{put_variant}/{log_id}", json={"what_was_wrong": "Via variant"}
        )
        assert put.status_code == 200
        assert put.json()["language_code"] == log_language
        entries = (await sqlite_client.get(f"/api/correction-log/{log_language}")).json()["entries"]
        assert entries[0]["what_was_wrong"] == "Via variant"
