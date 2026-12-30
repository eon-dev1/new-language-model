"""
Memories tools for MCP server.

Tools:
- list_language_notes: List all notes for a language
- search_language_notes: Search notes by phrase (case-insensitive)
- list_correction_log: List correction log entries with optional filtering
- search_correction_log: Search correction log entries across multiple fields

Storage:
- notes: one row per note in the ``notes`` table, with plain columns
- correction_log: one row per entry; the entry is a JSON document in ``data``,
  and ``language_code``, ``content_type`` and ``created_at`` are generated,
  indexed columns taken from it

Searches match in Python with ``fold_for_search`` on both the term and the
stored text, because SQLite's ``lower()`` and ``LIKE`` fold ASCII only. Both
tables are small per language, so each search reads all of a language's rows.
"""

import json
import math
import sqlite3
from typing import Any

from db_connector.sqlite_connection import run_db
from mcp_server.tools.base import (
    ToolError,
    error_response,
    success_response,
    validate_language,
)
from shared.storage_conventions import fold_for_search

VALID_CONTENT_TYPES = {"bible_verse", "dictionary_entry", "grammar_category"}

_CORRECTION_SEARCH_FIELDS = ("original_text", "what_was_wrong", "correction")


async def _read_notes(language_code: str) -> list[dict[str, str]]:
    """
    Return every note of a language, most recently modified first.

    `id DESC` breaks ties between notes modified in the same instant, so the
    order, and therefore which notes a limit keeps, is the same on every call.
    """

    def read(conn: sqlite3.Connection) -> list[tuple[str, str, str, str, str]]:
        return conn.execute(
            "SELECT id, title, text, created_at, updated_at FROM notes "
            "WHERE language_code = ? ORDER BY updated_at DESC, id DESC",
            (language_code,),
        ).fetchall()

    return [
        {
            "id": note_id,
            "title": title,
            "text": text,
            "created_at": created_at,
            "updated_at": updated_at,
        }
        for note_id, title, text, created_at, updated_at in await run_db(read)
    ]


def _correction_log_filter(language_code: str, content_type: str | None) -> tuple[str, list[Any]]:
    """
    Return the WHERE clause and its parameters for a language and optional content type.

    The clause is built only from constant fragments; every value is a bound
    parameter. Both columns are generated from the stored document and indexed
    together with created_at.
    """
    where = "language_code = ?"
    parameters: list[Any] = [language_code]
    if content_type is not None:
        where += " AND content_type = ?"
        parameters.append(content_type)
    return where, parameters


def _entry(row_id: str, data: str) -> dict[str, Any]:
    """A correction log entry as returned by the tools: the stored document plus its id."""
    return {**json.loads(data), "id": row_id}


async def list_language_notes(
    language_code: str,
    limit: int = 50,
) -> dict[str, Any]:
    """
    List all notes for a language, sorted by updated_at DESC (most recent first).

    Args:
        language_code: Language code (normalized before query)
        limit: Max notes to return (default 50, max 100)

    Returns:
        {language_code, notes: [...], count, total}
    """
    # Step 1: Normalize
    language_code = language_code.lower().replace(" ", "_").replace("-", "_")

    # Step 2: Validate
    try:
        await validate_language(language_code)
    except ToolError as e:
        return error_response(e)

    # Clamp limit
    if limit < 1:
        limit = 50
    elif limit > 100:
        limit = 100

    # Step 3: Fetch, already sorted
    notes = await _read_notes(language_code)
    total = len(notes)

    # Step 4: Paginate
    notes = notes[:limit]

    return success_response(
        {
            "language_code": language_code,
            "notes": notes,
            "count": len(notes),
            "total": total,
        }
    )


async def search_language_notes(
    language_code: str,
    search_term: str,
    limit: int = 50,
) -> dict[str, Any]:
    """
    Search notes by phrase (case-insensitive substring match on title or text).

    Args:
        language_code: Language code (normalized before query)
        search_term: Search phrase (empty string returns all notes)
        limit: Max notes to return (default 50, max 100)

    Returns:
        {language_code, search_term, notes: [...], count, total}
    """
    # Step 1: Normalize
    language_code = language_code.lower().replace(" ", "_").replace("-", "_")

    # Step 2: Validate
    try:
        await validate_language(language_code)
    except ToolError as e:
        return error_response(e)

    # Clamp limit
    if limit < 1:
        limit = 50
    elif limit > 100:
        limit = 100

    # Step 3: Fetch, already sorted by updated_at DESC
    notes = await _read_notes(language_code)

    # Step 4: Filter (empty search_term → return all, same as list). Each note
    # is tested once, so a match in both title and text returns it once.
    if search_term:
        folded_term = fold_for_search(search_term)
        matches = [
            note
            for note in notes
            if folded_term in fold_for_search(note["title"])
            or folded_term in fold_for_search(note["text"])
        ]
    else:
        matches = notes

    total = len(matches)

    # Step 5: Paginate
    matches = matches[:limit]

    return success_response(
        {
            "language_code": language_code,
            "search_term": search_term,
            "notes": matches,
            "count": len(matches),
            "total": total,
        }
    )


async def list_correction_log(
    language_code: str,
    content_type: str | None = None,
    page: int = 1,
    page_size: int = 50,
) -> dict[str, Any]:
    """
    List correction log entries with optional content_type filtering and pagination.

    Args:
        language_code: Language code (normalized before query)
        content_type: Optional filter (bible_verse | dictionary_entry | grammar_category)
        page: 1-indexed page number (default 1)
        page_size: Entries per page (default 50, max 100)

    Returns:
        {language_code, content_type, entries: [...], total, page, page_size, total_pages}
    """
    # Step 1: Normalize
    language_code = language_code.lower().replace(" ", "_").replace("-", "_")

    # Step 2: Validate language
    try:
        await validate_language(language_code)
    except ToolError as e:
        return error_response(e)

    # Validate content_type
    if content_type is not None and content_type not in VALID_CONTENT_TYPES:
        return error_response(
            ToolError(
                "invalid_input",
                f"Invalid content_type '{content_type}'. Must be one of: bible_verse, dictionary_entry, grammar_category",
                {"content_type": content_type},
            )
        )

    # Validate page
    if page < 1:
        return error_response(
            ToolError(
                "invalid_input",
                f"page must be >= 1, got {page}",
                {"page": page},
            )
        )

    # Clamp page_size
    if page_size < 1:
        page_size = 50
    elif page_size > 100:
        page_size = 100

    # Step 3: Count and fetch one page, newest first. `id` breaks ties between
    # entries written in the same instant, so pages never overlap or skip.
    where, parameters = _correction_log_filter(language_code, content_type)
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

    total_pages = math.ceil(total / page_size) if total > 0 else 0

    return success_response(
        {
            "language_code": language_code,
            "content_type": content_type,
            "entries": [_entry(row_id, data) for row_id, data in rows],
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
        }
    )


async def search_correction_log(
    language_code: str,
    search_term: str,
    content_type: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """
    Search correction log entries across original_text, what_was_wrong, correction fields.

    Reads and parses every entry of the language (and content type) on each
    call. That is fine while the log stays small: it is append-only with no
    delete route, and held 9 entries in total when this was written. If it grows
    large, filter in SQL on a stored folded column instead.

    Args:
        language_code: Language code (normalized before query)
        search_term: Search phrase (empty string returns all corrections)
        content_type: Optional filter (bible_verse | dictionary_entry | grammar_category)
        limit: Max entries to return (default 50, max 100)

    Returns:
        {language_code, search_term, content_type, entries: [...], count, total}
    """
    # Step 1: Normalize
    language_code = language_code.lower().replace(" ", "_").replace("-", "_")

    # Step 2: Validate language
    try:
        await validate_language(language_code)
    except ToolError as e:
        return error_response(e)

    # Validate content_type
    if content_type is not None and content_type not in VALID_CONTENT_TYPES:
        return error_response(
            ToolError(
                "invalid_input",
                f"Invalid content_type '{content_type}'. Must be one of: bible_verse, dictionary_entry, grammar_category",
                {"content_type": content_type},
            )
        )

    # Clamp limit
    if limit < 1:
        limit = 50
    elif limit > 100:
        limit = 100

    # Step 3: Fetch every entry of the language, newest first (`id` breaks ties)
    where, parameters = _correction_log_filter(language_code, content_type)

    def read_all(conn: sqlite3.Connection) -> list[tuple[str, str]]:
        return conn.execute(
            f"SELECT id, data FROM correction_log WHERE {where} "  # noqa: S608 -- where is built from constants
            "ORDER BY created_at DESC, id DESC",
            parameters,
        ).fetchall()

    entries = [_entry(row_id, data) for row_id, data in await run_db(read_all)]

    # Step 4: Filter (empty search_term → return all). A missing or null field
    # counts as empty text.
    if search_term:
        folded_term = fold_for_search(search_term)
        entries = [
            entry
            for entry in entries
            if any(
                folded_term in fold_for_search(entry.get(field) or "")
                for field in _CORRECTION_SEARCH_FIELDS
            )
        ]

    total = len(entries)

    # Step 5: Paginate
    entries = entries[:limit]

    return success_response(
        {
            "language_code": language_code,
            "search_term": search_term,
            "content_type": content_type,
            "entries": entries,
            "count": len(entries),
            "total": total,
        }
    )
