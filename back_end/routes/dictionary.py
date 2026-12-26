# dictionary.py
"""
Dictionary endpoints for language dictionary views.

Provides endpoints to:
- Fetch dictionary entries for a language
- Create/update dictionary entries
- Update human_verified status for entries
- Delete entries

Also home to the two dictionary writes shared with the MCP upsert tool
(``get_or_create_dictionary_id`` and ``upsert_entry``), so a dictionary row and
an entry row are written the same way whichever path saves them.
"""

import json
import logging
import sqlite3
import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Body, HTTPException, Path
from pydantic import BaseModel, ConfigDict, Field, field_validator

from db_connector.sqlite_connection import run_db
from shared.storage_conventions import normalize_word, utc_now_iso

from .dependencies import api_error

router = APIRouter()
logger = logging.getLogger(__name__)

_DEFAULT_CATEGORIES = ["noun", "verb", "adjective", "adverb", "other"]


# --- Shared writes (also used by mcp_server/tools/dictionary.py) ---


def get_or_create_dictionary_id(conn: sqlite3.Connection, language_code: str, now: str) -> str:
    """
    Return the id of ``language_code``'s dictionary, creating the row if absent.

    Must run inside a ``write=True`` ``run_db`` call. ``language_code`` must
    already be lowercased: the column's UNIQUE compares bytes, so ``Tok_Pisin``
    would create a second dictionary. The names are derived from the code
    (``tok_pisin`` becomes ``Tok Pisin`` / ``Tok Pisin Dictionary``).
    """
    language_name = language_code.replace("_", " ").title()
    conn.execute(
        "INSERT INTO dictionaries (id, language_code, dictionary_name, created_at, "
        "language_name, categories, metadata) VALUES (?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(language_code) DO NOTHING",
        (
            str(uuid.uuid4()),
            language_code,
            f"{language_name} Dictionary",
            now,
            language_name,
            json.dumps(_DEFAULT_CATEGORIES),
            json.dumps(
                {
                    "description": f"Dictionary for {language_code}",
                    "version": "1.0",
                    "status": "active",
                }
            ),
        ),
    )
    return conn.execute(
        "SELECT id FROM dictionaries WHERE language_code = ?", (language_code,)
    ).fetchone()[0]


def upsert_entry(
    conn: sqlite3.Connection,
    dictionary_id: str,
    word: str,
    definition: str,
    part_of_speech: str | None,
    examples: list[str],
    now: str,
) -> None:
    """
    Insert or replace one entry, marking it human-verified.

    ``word`` must already be in ``normalize_word`` form. Every value given
    replaces the stored one; a caller that wants to keep stored values for
    fields it was not given merges them in first. ``created_at`` is set only
    when the row has none, so an update never moves it.
    """
    conn.execute(
        "INSERT INTO entries (dictionary_id, word, definition, part_of_speech, examples, "
        "human_verified, created_at, updated_at) VALUES (?, ?, ?, ?, ?, 1, ?, ?) "
        "ON CONFLICT (dictionary_id, word) DO UPDATE SET "
        "definition = excluded.definition, part_of_speech = excluded.part_of_speech, "
        "examples = excluded.examples, human_verified = 1, updated_at = excluded.updated_at, "
        "created_at = COALESCE(entries.created_at, excluded.created_at)",
        (
            dictionary_id,
            word,
            definition,
            part_of_speech,
            json.dumps(examples, ensure_ascii=False),
            now,
            now,
        ),
    )


# --- Pydantic Models ---


class DictionaryEntry(BaseModel):
    """Single dictionary entry."""

    word: str
    definition: str = ""
    part_of_speech: str | None = None
    examples: list[str] = []
    human_verified: bool = False
    created_at: datetime | None = None
    updated_at: datetime | None = None


class EntriesResponse(BaseModel):
    """Response containing dictionary entries."""

    language_code: str
    entries: list[DictionaryEntry]
    count: int


class CreateEntryRequest(BaseModel):
    """Request to create or update a dictionary entry."""

    model_config = ConfigDict(extra="forbid")

    word: str = Field(..., min_length=1, max_length=200)
    definition: str = Field(..., min_length=1, max_length=5000)
    part_of_speech: str | None = None
    examples: list[str] = []
    # REST-only disambiguation signal: the word this form was opened with (or None if
    # opened blank). Lets the backend tell "renaming/creating" apart from "same-word edit"
    # without a separate immutable entry ID. Compared, never persisted (see mcp_server
    # exclusion below).
    original_word: str | None = None

    @field_validator("word")
    @classmethod
    def _word_not_blank(cls, value: str) -> str:
        # Rejects only; the value is not rewritten. Callers store
        # normalize_word(value), which would turn a blank word into "".
        if not value.strip():
            raise ValueError("word must not be blank")
        return value


class CreateEntryResponse(BaseModel):
    """Response confirming entry creation/update."""

    success: bool
    word: str
    language_code: str
    action: str  # "created" or "updated"


class VerifyEntryRequest(BaseModel):
    """Request to update entry verification status."""

    human_verified: bool


class VerifyEntryResponse(BaseModel):
    """Response confirming verification update."""

    success: bool
    word: str
    language_code: str
    human_verified: bool


class DeleteEntriesRequest(BaseModel):
    """Request to delete one or more dictionary entries by word."""

    model_config = ConfigDict(extra="forbid")

    words: list[Annotated[str, Field(max_length=200)]] = Field(..., min_length=1)


class DeleteEntriesResponse(BaseModel):
    """Response confirming the requested words are no longer in the dictionary."""

    success: bool
    language_code: str
    absent: list[str]


# --- Endpoints ---


@router.get("/dictionary/{language}/entries", response_model=EntriesResponse)
async def get_dictionary_entries(
    language: str = Path(..., description="Language code (e.g., 'kope', 'french')"),
) -> EntriesResponse:
    """
    Fetch all dictionary entries for a language.

    Returns entries sorted alphabetically by word. A language with no
    dictionary returns an empty list (not 404), so the UI can offer to
    create the first entry.

    Args:
        language: Target language code

    Returns:
        EntriesResponse with entries

    Raises:
        HTTPException: 500 on database error
    """
    try:
        language_code = language.lower().replace(" ", "_").replace("-", "_")

        rows = await run_db(
            lambda conn: conn.execute(
                "SELECT e.word, e.definition, e.part_of_speech, e.examples, e.human_verified, "
                "e.created_at, e.updated_at FROM entries e "
                "JOIN dictionaries d ON d.id = e.dictionary_id "
                "WHERE d.language_code = ? ORDER BY e.word",
                (language_code,),
            ).fetchall()
        )

        entries = [
            DictionaryEntry(
                word=word,
                definition=definition,
                part_of_speech=part_of_speech,
                examples=json.loads(examples),
                human_verified=bool(human_verified),
                created_at=created_at,
                updated_at=updated_at,
            )
            for word, definition, part_of_speech, examples, human_verified, created_at, updated_at in rows
        ]

        logger.info(f"Retrieved {len(entries)} dictionary entries for {language_code}")

        return EntriesResponse(language_code=language_code, entries=entries, count=len(entries))

    except HTTPException:
        raise
    except Exception as e:
        raise api_error(f"Fetch dictionary entries for {language}", e) from e


@router.post("/dictionary/{language}/entries", response_model=CreateEntryResponse)
async def create_or_update_entry(
    language: str = Path(..., description="Language code"),
    request: CreateEntryRequest = Body(...),
) -> CreateEntryResponse:
    """
    Create or update a dictionary entry.

    If the word already exists and ``original_word`` names the same word,
    updates it. If the word exists and the form was opened on a different
    word (or blank), returns 409 instead of overwriting it. Otherwise creates
    the entry, and the dictionary itself if the language has none. Renaming
    does not remove the entry under the old word. Auto-sets
    human_verified = true.

    Args:
        language: Target language code
        request: Entry data (word, definition, part_of_speech, examples)

    Returns:
        CreateEntryResponse confirming creation/update

    Raises:
        HTTPException: 409 on a word conflict, 500 on database error
    """
    try:
        language_code = language.lower().replace(" ", "_").replace("-", "_")
        word_normalized = normalize_word(request.word)
        # A real word can never equal None, so an absent original_word always
        # counts as "a different word" in the conflict check.
        original_normalized = (
            normalize_word(request.original_word) if request.original_word is not None else None
        )
        now = utc_now_iso()

        def save(conn: sqlite3.Connection) -> tuple[str, tuple | None]:
            # The existence check and the write share one write transaction, so
            # two concurrent creates of one word give one success and one 409.
            dictionary_id = get_or_create_dictionary_id(conn, language_code, now)
            existing = conn.execute(
                "SELECT definition, part_of_speech, created_at FROM entries "
                "WHERE dictionary_id = ? AND word = ?",
                (dictionary_id, word_normalized),
            ).fetchone()
            if existing is not None and original_normalized != word_normalized:
                return "conflict", existing
            upsert_entry(
                conn,
                dictionary_id,
                word_normalized,
                request.definition,
                request.part_of_speech,
                request.examples,
                now,
            )
            return ("updated" if existing is not None else "created"), None

        action, conflicting = await run_db(save, write=True)

        if action == "conflict":
            # This save would make two distinct logical entries share a normalized
            # word. Nothing was written.
            existing_def, existing_pos, _ = conflicting
            existing_def = existing_def or ""
            existing_def_preview = (
                existing_def[:200] + "…" if len(existing_def) > 200 else existing_def
            )
            raise HTTPException(
                status_code=409,
                detail={
                    "error": "word_conflict",
                    "word": word_normalized,
                    "message": f"An entry for '{word_normalized}' already exists.",
                    "existing_preview": {
                        "part_of_speech": existing_pos or None,
                        "definition": existing_def_preview,
                    },
                },
            )

        logger.info(
            f"{action.capitalize()} dictionary entry '{word_normalized}' for {language_code}"
        )

        return CreateEntryResponse(
            success=True, word=word_normalized, language_code=language_code, action=action
        )

    except HTTPException:
        raise
    except Exception as e:
        raise api_error(f"Create/update dictionary entry for {language}", e) from e


@router.patch("/dictionary/{language}/entries/{word}/verify", response_model=VerifyEntryResponse)
async def verify_dictionary_entry(
    language: str = Path(..., description="Language code"),
    word: str = Path(..., description="Word to verify"),
    request: VerifyEntryRequest = Body(...),
) -> VerifyEntryResponse:
    """
    Update human_verified status for a dictionary entry.

    The path word is matched in ``normalize_word`` form, so a differently
    cased or padded word finds the entry.

    Args:
        language: Target language code
        word: The word to verify
        request: Contains human_verified status

    Returns:
        VerifyEntryResponse confirming the update

    Raises:
        HTTPException: 404 if the dictionary or entry is not found, 500 on database error
    """
    try:
        language_code = language.lower().replace(" ", "_").replace("-", "_")
        word_normalized = normalize_word(word)
        now = utc_now_iso()

        def set_verified(conn: sqlite3.Connection) -> str:
            cursor = conn.execute(
                "UPDATE entries SET human_verified = ?, updated_at = ? "
                "WHERE dictionary_id = (SELECT id FROM dictionaries WHERE language_code = ?) "
                "AND word = ?",
                (int(request.human_verified), now, language_code, word_normalized),
            )
            if cursor.rowcount:
                return "updated"
            has_dictionary = conn.execute(
                "SELECT 1 FROM dictionaries WHERE language_code = ?", (language_code,)
            ).fetchone()
            return "no_entry" if has_dictionary else "no_dictionary"

        outcome = await run_db(set_verified, write=True)

        if outcome == "no_dictionary":
            raise HTTPException(status_code=404, detail=f"Dictionary not found for {language}")
        if outcome == "no_entry":
            raise HTTPException(status_code=404, detail=f"Entry '{word}' not found in dictionary")

        logger.info(
            f"Updated verification for '{word_normalized}' in "
            f"dictionary for {language_code}: {request.human_verified}"
        )

        return VerifyEntryResponse(
            success=True,
            word=word_normalized,
            language_code=language_code,
            human_verified=request.human_verified,
        )

    except HTTPException:
        raise
    except Exception as e:
        raise api_error(f"Verify dictionary entry {word} for {language}", e) from e


@router.post("/dictionary/{language}/entries/delete", response_model=DeleteEntriesResponse)
async def delete_dictionary_entries(
    language: str = Path(..., description="Language code"),
    request: DeleteEntriesRequest = Body(...),
) -> DeleteEntriesResponse:
    """
    Delete one or more dictionary entries by word (hard delete, no undo).

    Requested words go through ``normalize_word`` before matching, the form
    every stored word is in, so a differently cased or padded request word
    deletes the entry. A requested word not currently in the dictionary is
    treated the same as one just removed: both come back in `absent`, no
    error either way.
    """
    try:
        language_code = language.lower().replace(" ", "_").replace("-", "_")
        normalized_requested = sorted({normalize_word(w) for w in request.words})

        def delete(conn: sqlite3.Connection) -> int | None:
            row = conn.execute(
                "SELECT id FROM dictionaries WHERE language_code = ?", (language_code,)
            ).fetchone()
            if row is None:
                return None
            # The words are bound as one JSON array: the request has no maximum
            # length, and one placeholder per word would exceed SQLite's limit
            # on bound variables (32,766).
            cursor = conn.execute(
                "DELETE FROM entries WHERE dictionary_id = ? "
                "AND word IN (SELECT value FROM json_each(?))",
                (row[0], json.dumps(normalized_requested, ensure_ascii=False)),
            )
            return cursor.rowcount

        deleted_count = await run_db(delete, write=True)
        if deleted_count is None:
            raise HTTPException(status_code=404, detail=f"Dictionary not found for {language}")

        logger.info(f"Deleted {deleted_count} dictionary entries for {language_code}")

        return DeleteEntriesResponse(
            success=True, language_code=language_code, absent=normalized_requested
        )

    except HTTPException:
        raise
    except Exception as e:
        raise api_error(f"Delete dictionary entries for {language}", e) from e
