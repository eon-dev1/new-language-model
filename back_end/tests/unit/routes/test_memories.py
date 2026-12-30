# tests/unit/routes/test_memories.py
"""
Tests for GET/POST/PUT/DELETE /api/memories/{language}/notes.

Verifies:
- GET returns empty array (not 404) when the language has no notes
- POST creates a note; it appears in GET with the correct id
- Created notes have no human_verified field
- PUT updates title/text and updated_at; PUT with unknown id → 404
- DELETE removes the note; DELETE with unknown id → 404
- Title/text validators strip whitespace and reject empty-after-strip
- GET returns notes in creation order
- PUT and DELETE are scoped to the URL's language
- The URL language is normalized the same way on write and read
"""

import asyncio
import uuid
from datetime import datetime

import pytest
from httpx import AsyncClient

from tests.helpers import as_utc, seed_sqlite_notes

# === Fixture ===


@pytest.fixture
def clean_notes_language() -> str:
    """A unique test language code. The temp database is discarded with the test."""
    return f"test_mem_{uuid.uuid4().hex[:8]}"


# === Helper ===


async def _create_note(client: AsyncClient, lang: str, title: str, text: str) -> str:
    """POST a note and return the note_id."""
    resp = await client.post(f"/api/memories/{lang}/notes", json={"title": title, "text": text})
    assert resp.status_code == 200, f"Setup POST failed: {resp.text}"
    return resp.json()["note_id"]


# === Tests ===


class TestNotesEmptyState:
    """GET /api/memories/{language}/notes for a language with no notes."""

    @pytest.mark.asyncio
    async def test_get_notes_empty_language_returns_200(
        self, sqlite_client: AsyncClient, clean_notes_language: str
    ):
        """Language with no notes should return 200 with empty array, not 404."""
        resp = await sqlite_client.get(f"/api/memories/{clean_notes_language}/notes")
        assert resp.status_code == 200, f"Expected 200, got {resp.status_code}: {resp.text}"

        data = resp.json()
        assert data["language_code"] == clean_notes_language
        assert data["notes"] == []
        assert data["count"] == 0


class TestNotesCreate:
    """POST /api/memories/{language}/notes."""

    @pytest.mark.asyncio
    async def test_post_note_returns_success(
        self, sqlite_client: AsyncClient, clean_notes_language: str
    ):
        """POST should return success=True and a note_id."""
        resp = await sqlite_client.post(
            f"/api/memories/{clean_notes_language}/notes",
            json={"title": "Vowel rule", "text": "A useful language note"},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert isinstance(data["note_id"], str)
        assert len(data["note_id"]) > 0
        assert data["language_code"] == clean_notes_language

    @pytest.mark.asyncio
    async def test_post_note_appears_in_get(
        self, sqlite_client: AsyncClient, clean_notes_language: str
    ):
        """Created note should appear in GET response."""
        note_id = await _create_note(
            sqlite_client,
            clean_notes_language,
            "Vowel length",
            "Vowels are long in open syllables",
        )

        resp = await sqlite_client.get(f"/api/memories/{clean_notes_language}/notes")
        assert resp.status_code == 200
        data = resp.json()
        assert data["count"] == 1
        assert len(data["notes"]) == 1
        assert data["notes"][0]["id"] == note_id
        assert data["notes"][0]["title"] == "Vowel length"
        assert data["notes"][0]["text"] == "Vowels are long in open syllables"

    @pytest.mark.asyncio
    async def test_post_note_has_no_human_verified_field(
        self, sqlite_client: AsyncClient, clean_notes_language: str
    ):
        """Notes must NOT contain a human_verified field — presence implies trust."""
        await _create_note(sqlite_client, clean_notes_language, "Title", "Test note")

        resp = await sqlite_client.get(f"/api/memories/{clean_notes_language}/notes")
        note = resp.json()["notes"][0]
        assert "human_verified" not in note, "Notes must not have human_verified field"

    @pytest.mark.asyncio
    async def test_post_note_has_timestamps(
        self, sqlite_client: AsyncClient, clean_notes_language: str
    ):
        """Created note should have created_at and updated_at timestamps."""
        await _create_note(sqlite_client, clean_notes_language, "T", "Timestamped note")

        resp = await sqlite_client.get(f"/api/memories/{clean_notes_language}/notes")
        note = resp.json()["notes"][0]
        assert "created_at" in note
        assert "updated_at" in note

    @pytest.mark.asyncio
    async def test_post_multiple_notes(self, sqlite_client: AsyncClient, clean_notes_language: str):
        """Multiple POST calls should accumulate notes."""
        await _create_note(sqlite_client, clean_notes_language, "T1", "Note one")
        await _create_note(sqlite_client, clean_notes_language, "T2", "Note two")
        await _create_note(sqlite_client, clean_notes_language, "T3", "Note three")

        resp = await sqlite_client.get(f"/api/memories/{clean_notes_language}/notes")
        data = resp.json()
        assert data["count"] == 3
        texts = [n["text"] for n in data["notes"]]
        assert "Note one" in texts
        assert "Note two" in texts
        assert "Note three" in texts


class TestNotesUpdate:
    """PUT /api/memories/{language}/notes/{note_id}."""

    @pytest.mark.asyncio
    async def test_put_note_updates_title_and_text(
        self, sqlite_client: AsyncClient, clean_notes_language: str
    ):
        """PUT should update both title and text."""
        note_id = await _create_note(
            sqlite_client, clean_notes_language, "Old title", "Original text"
        )

        resp = await sqlite_client.put(
            f"/api/memories/{clean_notes_language}/notes/{note_id}",
            json={"title": "New title", "text": "Updated text"},
        )
        assert resp.status_code == 200
        assert resp.json()["success"] is True

        get = await sqlite_client.get(f"/api/memories/{clean_notes_language}/notes")
        note = next(n for n in get.json()["notes"] if n["id"] == note_id)
        assert note["title"] == "New title"
        assert note["text"] == "Updated text"

    @pytest.mark.asyncio
    async def test_put_note_updates_updated_at(
        self, sqlite_client: AsyncClient, clean_notes_language: str
    ):
        """PUT should change updated_at timestamp."""
        note_id = await _create_note(sqlite_client, clean_notes_language, "T", "Before update")

        get_before = await sqlite_client.get(f"/api/memories/{clean_notes_language}/notes")
        updated_at_before = next(n for n in get_before.json()["notes"] if n["id"] == note_id)[
            "updated_at"
        ]

        await asyncio.sleep(0.01)

        await sqlite_client.put(
            f"/api/memories/{clean_notes_language}/notes/{note_id}",
            json={"title": "T", "text": "After update"},
        )

        get_after = await sqlite_client.get(f"/api/memories/{clean_notes_language}/notes")
        updated_at_after = next(n for n in get_after.json()["notes"] if n["id"] == note_id)[
            "updated_at"
        ]

        # Compared as datetimes: the serialized form drops a zero fraction, so
        # string order is not time order.
        assert as_utc(updated_at_after) > as_utc(updated_at_before)

    @pytest.mark.asyncio
    async def test_put_nonexistent_note_returns_404(
        self, sqlite_client: AsyncClient, clean_notes_language: str
    ):
        """PUT with unknown note_id should return 404."""
        fake_id = str(uuid.uuid4())
        resp = await sqlite_client.put(
            f"/api/memories/{clean_notes_language}/notes/{fake_id}",
            json={"title": "T", "text": "Should not work"},
        )
        assert resp.status_code == 404


class TestNotesDelete:
    """DELETE /api/memories/{language}/notes/{note_id}."""

    @pytest.mark.asyncio
    async def test_delete_note_removes_it(
        self, sqlite_client: AsyncClient, clean_notes_language: str
    ):
        """DELETE should remove the note from GET results."""
        note_id = await _create_note(sqlite_client, clean_notes_language, "T", "To be deleted")

        resp = await sqlite_client.delete(f"/api/memories/{clean_notes_language}/notes/{note_id}")
        assert resp.status_code == 200
        assert resp.json()["success"] is True

        get = await sqlite_client.get(f"/api/memories/{clean_notes_language}/notes")
        ids = [n["id"] for n in get.json()["notes"]]
        assert note_id not in ids

    @pytest.mark.asyncio
    async def test_delete_reduces_count(
        self, sqlite_client: AsyncClient, clean_notes_language: str
    ):
        """Count should decrease by 1 after delete."""
        await _create_note(sqlite_client, clean_notes_language, "Keep", "Keep this")
        note_id = await _create_note(sqlite_client, clean_notes_language, "Del", "Delete this")

        await sqlite_client.delete(f"/api/memories/{clean_notes_language}/notes/{note_id}")

        get = await sqlite_client.get(f"/api/memories/{clean_notes_language}/notes")
        data = get.json()
        assert data["count"] == 1
        assert data["notes"][0]["text"] == "Keep this"

    @pytest.mark.asyncio
    async def test_delete_nonexistent_note_returns_404(
        self, sqlite_client: AsyncClient, clean_notes_language: str
    ):
        """DELETE with unknown note_id should return 404."""
        fake_id = str(uuid.uuid4())
        resp = await sqlite_client.delete(f"/api/memories/{clean_notes_language}/notes/{fake_id}")
        assert resp.status_code == 404


class TestNotesValidation:
    """POST/PUT validation — invalid inputs return correct error codes."""

    @pytest.mark.asyncio
    async def test_post_empty_text_returns_422(
        self, sqlite_client: AsyncClient, clean_notes_language: str
    ):
        """POST with empty text → 422."""
        resp = await sqlite_client.post(
            f"/api/memories/{clean_notes_language}/notes", json={"title": "T", "text": ""}
        )
        assert resp.status_code == 422, f"Expected 422, got {resp.status_code}: {resp.text}"

    @pytest.mark.asyncio
    async def test_post_empty_title_returns_422(
        self, sqlite_client: AsyncClient, clean_notes_language: str
    ):
        """POST with empty title → 422."""
        resp = await sqlite_client.post(
            f"/api/memories/{clean_notes_language}/notes", json={"title": "", "text": "Body"}
        )
        assert resp.status_code == 422, f"Expected 422, got {resp.status_code}: {resp.text}"

    @pytest.mark.asyncio
    async def test_post_missing_text_returns_422(
        self, sqlite_client: AsyncClient, clean_notes_language: str
    ):
        """POST without text field → 422."""
        resp = await sqlite_client.post(
            f"/api/memories/{clean_notes_language}/notes", json={"title": "T"}
        )
        assert resp.status_code == 422, f"Expected 422, got {resp.status_code}: {resp.text}"

    @pytest.mark.asyncio
    async def test_post_missing_title_returns_422(
        self, sqlite_client: AsyncClient, clean_notes_language: str
    ):
        """POST without title field → 422."""
        resp = await sqlite_client.post(
            f"/api/memories/{clean_notes_language}/notes", json={"text": "Body"}
        )
        assert resp.status_code == 422, f"Expected 422, got {resp.status_code}: {resp.text}"

    @pytest.mark.asyncio
    async def test_post_whitespace_only_text_returns_422(
        self, sqlite_client: AsyncClient, clean_notes_language: str
    ):
        """POST with whitespace-only text → 422 (validator strips first then checks)."""
        resp = await sqlite_client.post(
            f"/api/memories/{clean_notes_language}/notes", json={"title": "T", "text": "   "}
        )
        assert resp.status_code == 422, f"Expected 422, got {resp.status_code}: {resp.text}"

    @pytest.mark.asyncio
    async def test_post_whitespace_only_title_returns_422(
        self, sqlite_client: AsyncClient, clean_notes_language: str
    ):
        """POST with whitespace-only title → 422 (validator strips first then checks)."""
        resp = await sqlite_client.post(
            f"/api/memories/{clean_notes_language}/notes", json={"title": "   ", "text": "Body"}
        )
        assert resp.status_code == 422, f"Expected 422, got {resp.status_code}: {resp.text}"

    @pytest.mark.asyncio
    async def test_post_strips_surrounding_whitespace(
        self, sqlite_client: AsyncClient, clean_notes_language: str
    ):
        """POST with surrounding whitespace → 200, stored values are stripped."""
        resp = await sqlite_client.post(
            f"/api/memories/{clean_notes_language}/notes",
            json={"title": "  Padded title  ", "text": "  Padded body  "},
        )
        assert resp.status_code == 200, f"Expected 200, got {resp.status_code}: {resp.text}"
        note_id = resp.json()["note_id"]

        get = await sqlite_client.get(f"/api/memories/{clean_notes_language}/notes")
        note = next(n for n in get.json()["notes"] if n["id"] == note_id)
        assert note["title"] == "Padded title"
        assert note["text"] == "Padded body"

    @pytest.mark.asyncio
    async def test_post_title_too_long_returns_422(
        self, sqlite_client: AsyncClient, clean_notes_language: str
    ):
        """POST with title > 200 chars → 422."""
        resp = await sqlite_client.post(
            f"/api/memories/{clean_notes_language}/notes", json={"title": "x" * 201, "text": "Body"}
        )
        assert resp.status_code == 422, f"Expected 422, got {resp.status_code}: {resp.text}"

    @pytest.mark.asyncio
    async def test_put_empty_text_returns_422(
        self, sqlite_client: AsyncClient, clean_notes_language: str
    ):
        """PUT with empty text → 422."""
        note_id = await _create_note(sqlite_client, clean_notes_language, "T", "Original text")

        resp = await sqlite_client.put(
            f"/api/memories/{clean_notes_language}/notes/{note_id}", json={"title": "T", "text": ""}
        )
        assert resp.status_code == 422, f"Expected 422, got {resp.status_code}: {resp.text}"

    @pytest.mark.asyncio
    async def test_put_whitespace_only_title_returns_422(
        self, sqlite_client: AsyncClient, clean_notes_language: str
    ):
        """PUT with whitespace-only title → 422."""
        note_id = await _create_note(sqlite_client, clean_notes_language, "T", "Body")

        resp = await sqlite_client.put(
            f"/api/memories/{clean_notes_language}/notes/{note_id}",
            json={"title": "   ", "text": "Body"},
        )
        assert resp.status_code == 422, f"Expected 422, got {resp.status_code}: {resp.text}"


class TestNotesOrder:
    """GET returns notes in creation order, which the notes tab relies on."""

    @pytest.mark.asyncio
    async def test_get_returns_creation_order_not_insertion_order(
        self, sqlite_client: AsyncClient, sqlite_db, clean_notes_language: str
    ):
        """Rows inserted out of creation order (and out of id order) come back oldest first."""

        def note(note_id: str, day: int) -> dict:
            moment = datetime(2024, 1, day)
            return {
                "id": note_id,
                "title": note_id,
                "text": note_id,
                "created_at": moment,
                "updated_at": moment,
            }

        # Neither insertion order nor id order equals creation order, so the
        # test fails if the ORDER BY is removed or reduced to the id.
        seed_sqlite_notes(
            sqlite_db,
            [
                {
                    "language_code": clean_notes_language,
                    "notes": [note("n-1", 3), note("n-2", 1), note("n-3", 2)],
                }
            ],
        )

        resp = await sqlite_client.get(f"/api/memories/{clean_notes_language}/notes")
        assert resp.status_code == 200
        assert [n["id"] for n in resp.json()["notes"]] == ["n-2", "n-3", "n-1"]


class TestNotesLanguageScope:
    """A note can only be changed through its own language's URL."""

    @pytest.mark.asyncio
    async def test_put_and_delete_through_other_language_return_404(
        self, sqlite_client: AsyncClient, clean_notes_language: str
    ):
        """PUT and DELETE via language B on a note of language A → 404, note unchanged."""
        other_language = f"{clean_notes_language}_other"
        note_id = await _create_note(sqlite_client, clean_notes_language, "Mine", "Original")

        put = await sqlite_client.put(
            f"/api/memories/{other_language}/notes/{note_id}",
            json={"title": "Hijacked", "text": "Changed"},
        )
        assert put.status_code == 404

        delete = await sqlite_client.delete(f"/api/memories/{other_language}/notes/{note_id}")
        assert delete.status_code == 404

        get = await sqlite_client.get(f"/api/memories/{clean_notes_language}/notes")
        notes = get.json()["notes"]
        assert [(n["id"], n["title"], n["text"]) for n in notes] == [(note_id, "Mine", "Original")]


class TestNotesLanguageNormalization:
    """The URL language is stored lowercase with spaces and hyphens as underscores."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("written_as", ["Test-Lang", "test lang"])
    async def test_note_written_with_variant_is_listed_under_stored_code(
        self, sqlite_client: AsyncClient, written_as: str
    ):
        """A note created through a variant spelling is listed through `test_lang`."""
        note_id = await _create_note(sqlite_client, written_as, "T", "Normalized")

        resp = await sqlite_client.get("/api/memories/test_lang/notes")
        assert resp.status_code == 200
        assert resp.json()["language_code"] == "test_lang"
        assert [n["id"] for n in resp.json()["notes"]] == [note_id]
