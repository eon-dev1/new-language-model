# memories.py
"""
Notes endpoints for per-language free-form notes.

Provides endpoints to:
- Fetch all notes for a language
- Create a new note
- Update an existing note by UUID
- Delete a note by UUID

Each note is one row of the ``notes`` table. The language in the URL is
normalized to the stored form before every query; the routes do not check that
the language exists.
"""

import logging
import sqlite3
import uuid
from datetime import datetime

from fastapi import APIRouter, Body, HTTPException, Path
from pydantic import BaseModel, Field, field_validator

from db_connector.sqlite_connection import run_db
from shared.storage_conventions import utc_now_iso

from .dependencies import api_error

router = APIRouter()
logger = logging.getLogger(__name__)

TITLE_MAX = 200


# --- Pydantic Models ---


class NoteItem(BaseModel):
    """A single language note."""

    id: str
    title: str = Field(..., min_length=1, max_length=TITLE_MAX)
    text: str
    created_at: datetime
    updated_at: datetime


class NotesResponse(BaseModel):
    """Response containing all notes for a language."""

    language_code: str
    notes: list[NoteItem]
    count: int


class CreateNoteRequest(BaseModel):
    title: str = Field(..., max_length=TITLE_MAX)
    text: str

    @field_validator("title", "text")
    @classmethod
    def _strip_and_require(cls, v: str) -> str:
        # Strip first, then enforce non-empty. Field(min_length=1) alone would
        # accept "   " and let the route store an effectively empty value that
        # would then fail the next GET via NoteItem(min_length=1).
        v = v.strip()
        if not v:
            raise ValueError("must be non-empty after stripping whitespace")
        return v


class NoteActionResponse(BaseModel):
    """Response confirming a note action."""

    success: bool
    note_id: str
    language_code: str


# --- Endpoints ---


def _stored_language_code(language: str) -> str:
    """The form language codes are stored in: lowercase, spaces and hyphens as underscores."""
    return language.lower().replace(" ", "_").replace("-", "_")


@router.get("/memories/{language}/notes", response_model=NotesResponse)
async def get_notes(language: str = Path(..., description="Language code")) -> NotesResponse:
    """
    Fetch all notes for a language, oldest first.

    Returns an empty notes array (not 404) if the language has no notes.

    Raises:
        HTTPException: 500 on database error
    """
    try:
        language_code = _stored_language_code(language)

        def read(conn: sqlite3.Connection) -> list[tuple[str, str, str, str, str]]:
            # Creation order is the order the notes tab shows: it appends a new
            # note at the end and never re-sorts. `id` breaks ties so that the
            # order is stable between requests.
            return conn.execute(
                "SELECT id, title, text, created_at, updated_at FROM notes "
                "WHERE language_code = ? ORDER BY created_at, id",
                (language_code,),
            ).fetchall()

        rows = await run_db(read)

        notes = [
            NoteItem(id=note_id, title=title, text=text, created_at=created, updated_at=updated)
            for note_id, title, text, created, updated in rows
        ]

        return NotesResponse(language_code=language_code, notes=notes, count=len(notes))

    except HTTPException:
        raise
    except Exception as e:
        raise api_error(f"Fetch notes for {language}", e) from e


@router.post("/memories/{language}/notes", response_model=NoteActionResponse)
async def create_note(
    language: str = Path(..., description="Language code"),
    request: CreateNoteRequest = Body(...),
) -> NoteActionResponse:
    """
    Create a new note for a language.

    Raises:
        HTTPException: 500 on database error
    """
    try:
        language_code = _stored_language_code(language)
        note_id = str(uuid.uuid4())
        now = utc_now_iso()

        def insert(conn: sqlite3.Connection) -> None:
            conn.execute(
                "INSERT INTO notes (id, language_code, title, text, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (note_id, language_code, request.title, request.text, now, now),
            )

        await run_db(insert, write=True)

        logger.info(f"Created note {note_id} for {language_code}")

        return NoteActionResponse(success=True, note_id=note_id, language_code=language_code)

    except HTTPException:
        raise
    except Exception as e:
        raise api_error(f"Create note for {language}", e) from e


@router.put("/memories/{language}/notes/{note_id}", response_model=NoteActionResponse)
async def update_note(
    language: str = Path(..., description="Language code"),
    note_id: str = Path(..., description="Note UUID"),
    request: CreateNoteRequest = Body(...),
) -> NoteActionResponse:
    """
    Update the title and text of an existing note.

    Raises:
        HTTPException: 404 if no note has this id in this language, 500 on database error
    """
    try:
        language_code = _stored_language_code(language)
        now = utc_now_iso()

        def update(conn: sqlite3.Connection) -> int:
            # The language scope stops a note being changed through another
            # language's URL. rowcount counts rows matched, whether or not the
            # values changed.
            return conn.execute(
                "UPDATE notes SET title = ?, text = ?, updated_at = ? "
                "WHERE id = ? AND language_code = ?",
                (request.title, request.text, now, note_id, language_code),
            ).rowcount

        matched = await run_db(update, write=True)

        if matched == 0:
            raise HTTPException(
                status_code=404, detail=f"Note {note_id} not found for {language_code}"
            )

        logger.info(f"Updated note {note_id} for {language_code}")

        return NoteActionResponse(success=True, note_id=note_id, language_code=language_code)

    except HTTPException:
        raise
    except Exception as e:
        raise api_error(f"Update note {note_id} for {language}", e) from e


@router.delete("/memories/{language}/notes/{note_id}", response_model=NoteActionResponse)
async def delete_note(
    language: str = Path(..., description="Language code"),
    note_id: str = Path(..., description="Note UUID"),
) -> NoteActionResponse:
    """
    Delete a note by UUID.

    Raises:
        HTTPException: 404 if no note has this id in this language, 500 on database error
    """
    try:
        language_code = _stored_language_code(language)

        def delete(conn: sqlite3.Connection) -> int:
            # Scoped by language for the same reason as the update.
            return conn.execute(
                "DELETE FROM notes WHERE id = ? AND language_code = ?",
                (note_id, language_code),
            ).rowcount

        deleted = await run_db(delete, write=True)

        if deleted == 0:
            raise HTTPException(
                status_code=404, detail=f"Note {note_id} not found for {language_code}"
            )

        logger.info(f"Deleted note {note_id} for {language_code}")

        return NoteActionResponse(success=True, note_id=note_id, language_code=language_code)

    except HTTPException:
        raise
    except Exception as e:
        raise api_error(f"Delete note {note_id} for {language}", e) from e
