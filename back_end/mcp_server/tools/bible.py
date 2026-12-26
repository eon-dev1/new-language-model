"""
Bible tools for MCP server.

Tools:
- list_bible_books: Get all books for a language from the bible_books table
- get_chapter: Get all verses for a chapter (handles English vs non-English)
- get_bible_chunk: Paginated verse access for large text processing
- save_bible_batches: Save multiple batches of verses to files in one call
- get_parallel_verses: Fetch verses across multiple languages for side-by-side comparison
"""

import json
import re
import sqlite3
from collections import defaultdict
from math import ceil
from typing import Any

from db_connector.sqlite_connection import run_db
from mcp_server.tools.base import (
    VALID_FILENAME_PATTERN,
    ToolError,
    error_response,
    save_result_to_file,
    success_response,
    validate_book_code,
    validate_language,
)

DEFAULT_CHUNK_LIMIT = 100
MAX_CHUNK_LIMIT = 500

# Verse pages are alphabetical by book code (not canonical order): saved batch
# files depend on this order. The optional book filter is `(? IS NULL OR ...)` so
# the statement text stays fixed.
_VERSE_PAGE_SQL = (
    "SELECT book_code, chapter, verse, english_text, translated_text FROM bible_texts "
    "WHERE language_code = ? AND (? IS NULL OR book_code = ?) "
    "ORDER BY book_code, chapter, verse LIMIT ? OFFSET ?"
)
_VERSE_COUNT_SQL = (
    "SELECT COUNT(*) FROM bible_texts WHERE language_code = ? AND (? IS NULL OR book_code = ?)"
)


def _verse_text(is_english: bool, english_text: str | None, translated_text: str | None) -> str:
    """
    A verse's text for its language: the base language keeps its text in
    ``english_text``, every other language in ``translated_text``. NULL is "".
    """
    return (english_text if is_english else translated_text) or ""


def _clamp_limit(limit: int) -> int:
    """A limit below 1 means the default; the maximum is the cap."""
    return DEFAULT_CHUNK_LIMIT if limit < 1 else min(limit, MAX_CHUNK_LIMIT)


async def list_bible_books(language_code: str) -> dict[str, Any]:
    """
    Get all books for a language from the bible_books table.

    Args:
        language_code: Language to get books for

    Returns:
        {
            "books": [{code, name, chapter_count, testament, book_order}],
            "count": int
        }
    """
    # Validate language exists
    try:
        await validate_language(language_code)
    except ToolError as e:
        return error_response(e)

    # Canonical order, then book code for rows that have no position
    def read(conn: sqlite3.Connection) -> list[str]:
        rows = conn.execute(
            "SELECT data FROM bible_books WHERE language_code = ? "
            "ORDER BY canonical_order, book_code",
            (language_code.lower(),),
        ).fetchall()
        return [row[0] for row in rows]

    docs = [json.loads(data) for data in await run_db(read)]

    books = []
    for doc in docs:
        metadata = doc.get("metadata", {})
        books.append(
            {
                "code": doc["book_code"],
                "name": doc["book_name"],
                "chapter_count": doc["total_chapters"],
                "testament": metadata.get("testament"),
                "book_order": metadata.get("canonical_order"),
            }
        )

    return success_response({"books": books, "count": len(books)})


async def get_chapter(
    language_code: str,
    book_code: str,
    chapter: int,
) -> dict[str, Any]:
    """
    Get all verses for a chapter.

    Args:
        language_code: Language to get verses for
        book_code: Book code (e.g., "genesis", "1_chronicles")
        chapter: Chapter number

    Returns:
        {
            "verses": [{verse, text, human_verified?}],
            "count": int
        }

    Notes:
        - English verses have no human_verified field
        - Non-English verses include human_verified
        - Text field is normalized from english_text or translated_text
    """
    # Validate language exists
    try:
        lang_doc = await validate_language(language_code)
    except ToolError as e:
        return error_response(e)

    # Validate and normalize book code
    try:
        book_code = validate_book_code(book_code)
    except ToolError as e:
        return error_response(e)

    # Check if language is English (special case)
    is_english = lang_doc.get("is_base_language", False)

    def read(conn: sqlite3.Connection):
        rows = conn.execute(
            "SELECT verse, english_text, translated_text, human_verified FROM bible_texts "
            "WHERE language_code = ? AND book_code = ? AND chapter = ? ORDER BY verse",
            (language_code.lower(), book_code, chapter),
        ).fetchall()
        # Only an empty chapter needs to know whether the book exists at all.
        book_count = 0
        if not rows:
            book_count = conn.execute(
                "SELECT COUNT(*) FROM bible_texts WHERE language_code = ? AND book_code = ?",
                (language_code.lower(), book_code),
            ).fetchone()[0]
        return rows, book_count

    rows, book_count = await run_db(read)

    # Check if chapter exists (has any verses)
    if not rows:
        if book_count == 0:
            return error_response(
                ToolError(
                    "not_found",
                    f"Book '{book_code}' not found for language '{language_code}'",
                    {"language_code": language_code, "book_code": book_code},
                )
            )
        return error_response(
            ToolError(
                "not_found",
                f"Chapter {chapter} not found in '{book_code}'",
                {"book_code": book_code, "chapter": chapter},
            )
        )

    verses = []
    for verse_number, english_text, translated_text, human_verified in rows:
        verse_data = {
            "verse": verse_number,
            "text": _verse_text(is_english, english_text, translated_text),
        }

        # Include human_verified only for non-English
        if not is_english:
            verse_data["human_verified"] = bool(human_verified)

        verses.append(verse_data)

    return success_response({"verses": verses, "count": len(verses)})


async def get_bible_chunk(
    language_code: str,
    book_code: str | None = None,
    offset: int = 0,
    limit: int = 100,
    save_to_file: str | None = None,
) -> dict[str, Any]:
    """
    Get paginated verses for large text processing.

    Args:
        language_code: Language to get verses for
        book_code: Optional book filter
        offset: Number of verses to skip (default 0; a negative value is 0)
        limit: Maximum verses to return (default 100, max 500; below 1 means the default)
        save_to_file: Optional filename to save results to temp_files/ directory.
                      If provided, returns {saved_to, record_count} instead of full data.

    Returns:
        If save_to_file is None:
            {
                "verses": [{book_code, chapter, verse, text}],
                "total": int,
                "offset": int,
                "limit": int
            }
        If save_to_file is provided:
            {
                "saved_to": "/absolute/path/to/file.json",
                "record_count": int,
                "filename": "file.json"
            }
    """
    # Validate language exists
    try:
        lang_doc = await validate_language(language_code)
    except ToolError as e:
        return error_response(e)

    # Validate book code if provided
    if book_code:
        try:
            book_code = validate_book_code(book_code)
        except ToolError as e:
            return error_response(e)

    limit = _clamp_limit(limit)
    offset = max(offset, 0)

    # Check if language is English
    is_english = lang_doc.get("is_base_language", False)

    def read(conn: sqlite3.Connection):
        total = conn.execute(
            _VERSE_COUNT_SQL, (language_code.lower(), book_code, book_code)
        ).fetchone()[0]
        rows = conn.execute(
            _VERSE_PAGE_SQL,
            (language_code.lower(), book_code, book_code, limit, offset),
        ).fetchall()
        return total, rows

    total, rows = await run_db(read)

    verses = [
        {
            "book_code": code,
            "chapter": chapter,
            "verse": verse,
            "text": _verse_text(is_english, english_text, translated_text),
        }
        for code, chapter, verse, english_text, translated_text in rows
    ]

    result = {
        "verses": verses,
        "total": total,
        "offset": offset,
        "limit": limit,
    }

    # Save to file if requested
    if save_to_file is not None:
        try:
            file_result = save_result_to_file(
                result,
                filename=save_to_file,
                prefix=f"{language_code}_verses",
            )
            return success_response(file_result)
        except ToolError as e:
            return error_response(e)

    return success_response(result)


async def save_bible_batches(
    language_code: str,
    batch_size: int = 500,
    batch_start: int = 1,
    batch_end: int | None = None,
    book_code: str | None = None,
    filename_prefix: str | None = None,
) -> dict[str, Any]:
    """
    Save multiple batches of Bible verses to files in a single tool call.

    Solves the "N batches = N approvals" problem by saving all batches with one approval.

    Args:
        language_code: Language to export (e.g., 'bughotu')
        batch_size: Verses per batch (1-500, default 500)
        batch_start: First batch number, 1-indexed (default 1)
        batch_end: Last batch number inclusive (None = all remaining)
        book_code: Optional book filter
        filename_prefix: Prefix for files (default: '{lang}_batch')

    Returns:
        {
            "batches_saved": int,
            "files": [{batch, filename, saved_to, record_count}],
            "verses_saved": int,
            "first_batch": int,
            "last_batch": int,
            "total_batches_available": int
        }
    """
    # === Phase 1: Parameter Validation (no DB calls) ===

    # Validate batch_size (1-500)
    if not (1 <= batch_size <= 500):
        return error_response(
            ToolError(
                "invalid_input",
                "batch_size must be 1-500",
                {"batch_size": batch_size},
            )
        )

    # Validate batch_start (>= 1, 1-indexed)
    if batch_start < 1:
        return error_response(
            ToolError(
                "invalid_input",
                "batch_start must be >= 1",
                {"batch_start": batch_start},
            )
        )

    # Validate explicit batch range (start > end is invalid)
    if batch_end is not None and batch_start > batch_end:
        return error_response(
            ToolError(
                "invalid_input",
                "batch_start cannot be greater than batch_end",
                {"batch_start": batch_start, "batch_end": batch_end},
            )
        )

    # Validate filename_prefix if provided (alphanumeric, underscore, hyphen)
    # Normalize empty/whitespace prefix to None (use default)
    if filename_prefix is not None:
        filename_prefix = filename_prefix.strip() or None

    if filename_prefix is not None and not re.match(VALID_FILENAME_PATTERN, filename_prefix):
        return error_response(
            ToolError(
                "invalid_input",
                f"Invalid filename_prefix '{filename_prefix}'. Use only letters, numbers, underscore, hyphen.",
                {"filename_prefix": filename_prefix},
            )
        )

    # === Phase 2: Data Validation (DB calls) ===

    # Validate language exists
    try:
        lang_doc = await validate_language(language_code)
    except ToolError as e:
        return error_response(e)

    # Validate book code if provided
    if book_code:
        try:
            book_code = validate_book_code(book_code)
        except ToolError as e:
            return error_response(e)

    # === Phase 3: Count and Calculate ===

    is_english = lang_doc.get("is_base_language", False)

    lang = language_code.lower()

    # Count total verses
    total_verses = (
        await run_db(
            lambda conn: conn.execute(_VERSE_COUNT_SQL, (lang, book_code, book_code)).fetchone()
        )
    )[0]

    # Calculate total batches
    total_batches = ceil(total_verses / batch_size) if total_verses > 0 else 0

    # Handle empty result (0 verses)
    if total_batches == 0:
        return success_response(
            {
                "batches_saved": 0,
                "files": [],
                "verses_saved": 0,
                "first_batch": 0,
                "last_batch": 0,
                "total_batches_available": 0,
            }
        )

    # Resolve batch_end (None → all, clamp if > total)
    resolved_end = batch_end if batch_end is not None else total_batches
    resolved_end = min(resolved_end, total_batches)

    # Handle start > total_batches (empty result, not error)
    if batch_start > total_batches:
        return success_response(
            {
                "batches_saved": 0,
                "files": [],
                "verses_saved": 0,
                "first_batch": batch_start,
                "last_batch": batch_start,
                "total_batches_available": total_batches,
            }
        )

    # === Phase 4: Loop and Save ===

    prefix = filename_prefix or f"{language_code.lower()}_batch"
    files = []
    total_saved = 0

    for batch_num in range(batch_start, resolved_end + 1):
        # Calculate offset (1-indexed batch → 0-indexed offset)
        offset = (batch_num - 1) * batch_size

        # Query verses for this batch
        def read_page(conn: sqlite3.Connection, offset=offset):
            return conn.execute(
                _VERSE_PAGE_SQL,
                (lang, book_code, book_code, batch_size, offset),
            ).fetchall()

        rows = await run_db(read_page)

        verses = [
            {
                "book_code": code,
                "chapter": chapter,
                "verse": verse,
                "text": _verse_text(is_english, english_text, translated_text),
            }
            for code, chapter, verse, english_text, translated_text in rows
        ]

        # Build result structure for this batch
        batch_result = {
            "verses": verses,
            "batch": batch_num,
            "offset": offset,
            "limit": batch_size,
        }

        # Save to file with zero-padded batch number
        filename = f"{prefix}_{batch_num:03d}"
        try:
            file_info = save_result_to_file(batch_result, filename=filename)
            files.append(
                {
                    "batch": batch_num,
                    "filename": file_info["filename"],
                    "saved_to": file_info["saved_to"],
                    "record_count": len(verses),
                }
            )
            total_saved += len(verses)
        except ToolError as e:
            return error_response(e)

    # === Phase 5: Return Summary ===

    return success_response(
        {
            "batches_saved": len(files),
            "files": files,
            "verses_saved": total_saved,
            "first_batch": batch_start,
            "last_batch": resolved_end,
            "total_batches_available": total_batches,
        }
    )


async def get_parallel_verses(
    language_codes: list[str],
    book_code: str,
    chapter: int,
    verse_start: int | None = None,
    verse_end: int | None = None,
    save_to_file: str | None = None,
) -> dict[str, Any]:
    """
    Fetch the same verses across multiple languages for side-by-side comparison.

    Args:
        language_codes: Languages to compare (2-10 unique languages)
        book_code: Book code (e.g., 'genesis', 'john')
        chapter: Chapter number (1-indexed)
        verse_start: Starting verse (default: 1)
        verse_end: Ending verse (default: all in chapter)
        save_to_file: Optional filename to save results (required for >200 verses)

    Returns:
        {
            "parallel_verses": [{book_code, chapter, verse, translations: {lang: {text, human_verified?}}}],
            "languages": [str],
            "book_code": str,
            "chapter": int,
            "verse_range": [start, end],
            "count": int,
            "missing_translations": {lang: [verse_nums]}
        }

    Notes:
        - human_verified field only appears for non-English languages
    """
    # === Phase 1: Input Validation ===

    # 1. Check for empty input
    if not language_codes:
        return error_response(ToolError("invalid_input", "language_codes cannot be empty"))

    # 2. Normalize and deduplicate FIRST (case-insensitive)
    language_codes = list(dict.fromkeys(code.lower().strip() for code in language_codes))

    # 3. Validate language count AFTER deduplication
    if len(language_codes) < 2:
        return error_response(
            ToolError("invalid_input", "At least 2 unique languages required for comparison")
        )

    if len(language_codes) > 10:
        return error_response(ToolError("invalid_input", "Maximum 10 languages per request"))

    # 4. Validate chapter
    if chapter < 1:
        return error_response(ToolError("invalid_input", "chapter must be >= 1"))

    # 5. Validate verse range
    if verse_start is not None and verse_start < 1:
        return error_response(ToolError("invalid_input", "verse_start must be >= 1"))

    if verse_start is not None and verse_end is not None and verse_start > verse_end:
        return error_response(ToolError("invalid_input", "verse_start cannot exceed verse_end"))

    # 6. Validate all languages exist (fail-fast) and store config
    lang_configs = {}
    for code in language_codes:
        try:
            lang_doc = await validate_language(code)
            is_base = lang_doc.get("is_base_language", False)
            lang_configs[code] = {"is_base": is_base}
        except ToolError as e:
            return error_response(e)

    # 7. Validate and normalize book code
    try:
        book_code = validate_book_code(book_code)
    except ToolError as e:
        return error_response(e)

    # === Phase 2: Response Size Protection ===

    MAX_VERSES = 200

    # Estimate verse count from the chapter metadata in bible_books, taken from
    # the first language (in request order) that has it. The verses themselves
    # are read in the same transaction.
    def read_chapter_size(conn: sqlite3.Connection) -> int | None:
        rows = conn.execute(
            "SELECT language_code, data FROM bible_books WHERE book_code = ? "
            "AND language_code IN (SELECT value FROM json_each(?))",
            (book_code, json.dumps(language_codes)),
        ).fetchall()
        documents = {code: json.loads(data) for code, data in rows}
        for code in language_codes:
            for ch in documents.get(code, {}).get("chapters", []):
                if ch.get("chapter") == chapter:
                    return ch.get("verse_count")
        return None

    chapter_verse_count = await run_db(read_chapter_size)

    # Calculate verse count for request
    if verse_start is not None and verse_end is not None:
        verse_count = verse_end - verse_start + 1
    elif chapter_verse_count is not None:
        if verse_start is not None:
            verse_count = chapter_verse_count - verse_start + 1
        elif verse_end is not None:
            verse_count = verse_end
        else:
            verse_count = chapter_verse_count
    else:
        # Unknown chapter size - allow query but check actual results
        verse_count = None

    if verse_count is not None and verse_count > MAX_VERSES and save_to_file is None:
        return error_response(
            ToolError(
                "response_too_large",
                f"Requested {verse_count} verses exceeds {MAX_VERSES} limit. "
                f"Use save_to_file parameter or specify a smaller verse range.",
                {"verse_count": verse_count, "max_verses": MAX_VERSES},
            )
        )

    # === Phase 3: Query ===

    def read_verses(conn: sqlite3.Connection):
        # Both text columns are read; each language uses its own below.
        return conn.execute(
            "SELECT verse, language_code, english_text, translated_text, human_verified "
            "FROM bible_texts WHERE book_code = ? AND chapter = ? "
            "AND language_code IN (SELECT value FROM json_each(?)) "
            "AND (? IS NULL OR verse >= ?) AND (? IS NULL OR verse <= ?) ORDER BY verse",
            (
                book_code,
                chapter,
                json.dumps(language_codes),
                verse_start,
                verse_start,
                verse_end,
                verse_end,
            ),
        ).fetchall()

    rows = await run_db(read_verses)

    # === Phase 4: Group by verse ===
    # The table's UNIQUE key allows one row per language and verse.

    verses_by_number = defaultdict(dict)
    all_verse_nums = set()

    for verse_num, lang_code, english_text, translated_text, human_verified in rows:
        all_verse_nums.add(verse_num)

        config = lang_configs[lang_code]
        translation_data = {"text": (english_text if config["is_base"] else translated_text) or ""}

        # Add human_verified only for non-English
        if not config["is_base"]:
            translation_data["human_verified"] = bool(human_verified)

        verses_by_number[verse_num][lang_code] = translation_data

    # === Phase 5: Build Response ===

    # Sort verse numbers
    sorted_verses = sorted(all_verse_nums)

    # Check actual response size
    if len(sorted_verses) > MAX_VERSES and save_to_file is None:
        return error_response(
            ToolError(
                "response_too_large",
                f"Result contains {len(sorted_verses)} verses, exceeds {MAX_VERSES} limit. "
                f"Use save_to_file parameter or specify a smaller verse range.",
                {"verse_count": len(sorted_verses), "max_verses": MAX_VERSES},
            )
        )

    # Build parallel_verses array
    parallel_verses = [
        {
            "book_code": book_code,
            "chapter": chapter,
            "verse": verse_num,
            "translations": verses_by_number[verse_num],
        }
        for verse_num in sorted_verses
    ]

    # Build missing_translations
    missing_translations = {}
    for lang_code in language_codes:
        missing = [v for v in sorted_verses if lang_code not in verses_by_number[v]]
        if missing:
            missing_translations[lang_code] = missing

    # Determine verse range for response
    if sorted_verses:
        actual_start = sorted_verses[0]
        actual_end = sorted_verses[-1]
    else:
        actual_start = verse_start or 1
        actual_end = verse_end or actual_start

    result = {
        "parallel_verses": parallel_verses,
        "languages": language_codes,
        "book_code": book_code,
        "chapter": chapter,
        "verse_range": [actual_start, actual_end],
        "count": len(parallel_verses),
        "missing_translations": missing_translations,
    }

    # === Phase 6: Save to file if requested ===

    if save_to_file is not None:
        try:
            file_result = save_result_to_file(
                result,
                filename=save_to_file,
                prefix=f"parallel_{book_code}_{chapter}",
            )
            return success_response(file_result)
        except ToolError as e:
            return error_response(e)

    return success_response(result)
