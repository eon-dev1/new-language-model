# correction_log.py
"""
Correction log endpoints for tracking AI content corrections.

Provides endpoints to:
- Append a new correction log entry (POST)
- Fetch paginated log entries with optional content_type filter (GET)
- Edit the what_was_wrong text of one entry (PUT); no other field of an entry
  changes after it is appended, and there is no delete route

Entries live in the ``correction_log`` table as one JSON document each; the
language, content type and creation time are also generated columns so that
paging and filtering use an index.
"""

import json
import logging
import sqlite3
import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Path, Query
from pydantic import BaseModel, Field

from db_connector.sqlite_connection import run_db
from shared.storage_conventions import utc_now_iso

from .dependencies import api_error

router = APIRouter()
logger = logging.getLogger(__name__)

VALID_CONTENT_TYPES = {"bible_verse", "dictionary_entry", "grammar_category"}


# --- Pydantic Models ---


class AppendCorrectionRequest(BaseModel):
    content_type: str = Field(..., description="bible_verse | dictionary_entry | grammar_category")
    content_reference: dict[str, Any] = Field(
        ..., description="Reference object (shape varies by content_type)"
    )
    original_text: str = Field(..., min_length=1)
    what_was_wrong: str = Field(..., min_length=1)
    correction: str = Field(..., min_length=1)


class AppendCorrectionResponse(BaseModel):
    success: bool
    log_id: str
    language_code: str


class CorrectionLogEntry(BaseModel):
    id: str
    content_type: str
    content_reference: dict[str, Any]
    original_text: str
    what_was_wrong: str
    correction: str
    created_at: datetime


class CorrectionLogResponse(BaseModel):
    language_code: str
    entries: list[CorrectionLogEntry]
    total: int
    page: int
    page_size: int


class UpdateWhatWasWrongRequest(BaseModel):
    what_was_wrong: str


# --- Endpoints ---


def _stored_language_code(language: str) -> str:
    """The form language codes are stored in: lowercase, spaces and hyphens as underscores."""
    return language.lower().replace(" ", "_").replace("-", "_")


@router.post("/correction-log/{language}", response_model=AppendCorrectionResponse, status_code=201)
async def append_correction_log(
    language: str = Path(..., description="Language code"),
    request: AppendCorrectionRequest = Body(...),
) -> AppendCorrectionResponse:
    """
    Append a correction log entry.

    Each call inserts a new row; an entry's content is never replaced, and the
    only field that can change afterwards is ``what_was_wrong`` (see the PUT route).

    Raises:
        HTTPException: 400 if content_type invalid, 500 on database error
    """
    try:
        if request.content_type not in VALID_CONTENT_TYPES:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid content_type: {request.content_type}. Must be one of: {sorted(VALID_CONTENT_TYPES)}",
            )

        language_code = _stored_language_code(language)
        log_id = str(uuid.uuid4())
        document = {
            "language_code": language_code,
            "content_type": request.content_type,
            "content_reference": request.content_reference,
            "original_text": request.original_text,
            "what_was_wrong": request.what_was_wrong,
            "correction": request.correction,
            "created_at": utc_now_iso(),
        }

        def insert(conn: sqlite3.Connection) -> None:
            conn.execute(
                "INSERT INTO correction_log (id, data) VALUES (?, ?)",
                (log_id, json.dumps(document, ensure_ascii=False)),
            )

        await run_db(insert, write=True)

        logger.info(
            f"Appended correction log {log_id} ({request.content_type}) for {language_code}"
        )

        return AppendCorrectionResponse(success=True, log_id=log_id, language_code=language_code)

    except HTTPException:
        raise
    except Exception as e:
        raise api_error(f"Append correction log for {language}", e) from e


@router.get("/correction-log/{language}", response_model=CorrectionLogResponse)
async def get_correction_log(
    language: str = Path(..., description="Language code"),
    content_type: str | None = Query(None, description="Filter by content_type"),
    page: int = Query(1, ge=1, description="Page number (1-based)"),
    page_size: int = Query(20, ge=1, le=100, description="Entries per page"),
) -> CorrectionLogResponse:
    """
    Fetch paginated correction log entries for a language.

    Returns empty entries list (not 404) when no entries exist.

    Raises:
        HTTPException: 400 if content_type invalid, 500 on database error
    """
    try:
        if content_type is not None and content_type not in VALID_CONTENT_TYPES:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid content_type: {content_type}. Must be one of: {sorted(VALID_CONTENT_TYPES)}",
            )

        language_code = _stored_language_code(language)
        # Both columns are generated from the stored document and indexed together
        # with created_at. `id` breaks ties between entries written in the same instant.
        where = "language_code = ?"
        parameters: list[Any] = [language_code]
        if content_type:
            where += " AND content_type = ?"
            parameters.append(content_type)
        offset = (page - 1) * page_size

        def read_page(conn: sqlite3.Connection) -> tuple[int, list[tuple[str, str]]]:
            total = conn.execute(
                f"SELECT COUNT(*) FROM correction_log WHERE {where}",  # noqa: S608 -- where is built from constants
                parameters,
            ).fetchone()[0]
            rows = conn.execute(
                f"SELECT id, data FROM correction_log WHERE {where} "  # noqa: S608 -- where is built from constants
                "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                [*parameters, page_size, offset],
            ).fetchall()
            return total, rows

        total, rows = await run_db(read_page)

        entries = []
        for row_id, data in rows:
            document = json.loads(data)
            entries.append(
                CorrectionLogEntry(
                    id=row_id,
                    content_type=document["content_type"],
                    content_reference=document["content_reference"],
                    original_text=document["original_text"],
                    what_was_wrong=document["what_was_wrong"],
                    correction=document["correction"],
                    created_at=document["created_at"],
                )
            )

        logger.info(
            f"Fetched correction log for {language_code}: "
            f"page {page}/{-(-total // page_size) or 1}, {len(entries)} entries"
        )

        return CorrectionLogResponse(
            language_code=language_code,
            entries=entries,
            total=total,
            page=page,
            page_size=page_size,
        )

    except HTTPException:
        raise
    except Exception as e:
        raise api_error(f"Fetch correction log for {language}", e) from e


@router.put("/correction-log/{language}/{log_id}", response_model=AppendCorrectionResponse)
async def update_correction_log_entry(
    language: str = Path(..., description="Language code"),
    log_id: str = Path(..., description="Log entry id, as returned when it was appended"),
    request: UpdateWhatWasWrongRequest = Body(...),
) -> AppendCorrectionResponse:
    """
    Update the what_was_wrong field of an existing correction log entry.

    All other fields are immutable. Extra body fields are ignored by Pydantic.

    Raises:
        HTTPException: 404 if no entry has this id in this language (an id that
            matches nothing, in any format, is simply not found)
        HTTPException: 500 on database error
    """
    try:
        language_code = _stored_language_code(language)

        def update(conn: sqlite3.Connection) -> int:
            # json_set binds the text as a JSON string even when it looks like JSON.
            # rowcount counts rows matched, whether or not the value changed, so
            # saving the same text twice still succeeds.
            return conn.execute(
                "UPDATE correction_log SET data = json_set(data, '$.what_was_wrong', ?) "
                "WHERE id = ? AND language_code = ?",
                (request.what_was_wrong, log_id, language_code),
            ).rowcount

        matched = await run_db(update, write=True)

        if matched == 0:
            raise HTTPException(status_code=404, detail=f"Correction log entry {log_id} not found")

        logger.info(f"Updated what_was_wrong for correction log {log_id} ({language_code})")

        return AppendCorrectionResponse(success=True, log_id=log_id, language_code=language_code)

    except HTTPException:
        raise
    except Exception as e:
        raise api_error(f"Update correction log {log_id} for {language}", e) from e
