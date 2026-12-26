# bible_reader.py
"""
Bible reader endpoints for fetching verses and updating verification status.

Provides endpoints to:
- Fetch paired verses (English + translation) for a chapter
- Update human_verified status for individual verses
"""

import asyncio
import logging
import sqlite3
import uuid

from fastapi import APIRouter, HTTPException, Path, Query
from pydantic import BaseModel

from db_connector.sqlite_connection import run_db
from shared.storage_conventions import fold_for_search, utc_now_iso
from utils.phrase_index import scheduler as phrase_index_scheduler
from utils.usfm_parser.usfm_book_codes import get_all_book_codes
from utils.word_index.builder import build_word_index

from .dependencies import api_error

# Lock to prevent concurrent word index rebuilds
_rebuild_lock = asyncio.Lock()

# The event loop holds only a weak reference to running tasks, so a
# fire-and-forget task with no other reference can be garbage-collected
# mid-run. Each task removes itself from this set when it finishes.
_background_tasks: set[asyncio.Task] = set()

router = APIRouter()
logger = logging.getLogger(__name__)


def _recount_verified(conn: sqlite3.Connection, language_code: str) -> None:
    """
    Set the language's ``translation_stats.verses_verified`` to its verified verse count.

    A recount, not an increment: clicking the same state twice would otherwise
    drift the counter. Must run in the same write transaction as the verse
    change. A language with no ``languages`` row is left alone.
    """
    conn.execute(
        "UPDATE languages SET data = json_set(data, '$.translation_stats.verses_verified', "
        "(SELECT COUNT(*) FROM bible_texts WHERE language_code = ? AND human_verified = 1)) "
        "WHERE language_code = ?",
        (language_code, language_code),
    )


class VerseData(BaseModel):
    """Individual verse with paired English and translation text."""

    verse: int
    english_text: str
    translated_text: str
    human_verified: bool


class ChapterResponse(BaseModel):
    """Response containing all verses for a chapter."""

    language_code: str
    book_code: str
    chapter: int
    verses: list[VerseData]
    count: int


class VerifyVerseRequest(BaseModel):
    """Request to update verse verification status."""

    human_verified: bool


class VerifyVerseResponse(BaseModel):
    """Response confirming verification update."""

    success: bool
    language_code: str
    book_code: str
    chapter: int
    verse: int
    human_verified: bool


class UpdateVerseTextRequest(BaseModel):
    """Request to update verse translated text."""

    translated_text: str


class UpdateVerseTextResponse(BaseModel):
    """Response confirming verse text update."""

    success: bool
    language_code: str
    book_code: str
    chapter: int
    verse: int
    translated_text: str
    human_verified: bool


@router.get("/verses/{language}/{book_code}/{chapter}", response_model=ChapterResponse)
async def get_chapter_verses(
    language: str = Path(..., description="Language code (e.g., 'kope', 'french')"),
    book_code: str = Path(..., description="Book code (e.g., 'GEN', 'MAT')"),
    chapter: int = Path(..., ge=1, description="Chapter number"),
) -> ChapterResponse:
    """
    Fetch all verses for a specific chapter with both English and translated text.

    Returns paired verses with English text on left and translation on right,
    along with human_verified status for each verse.

    Args:
        language: Target language code
        book_code: Bible book code
        chapter: Chapter number (1-based)

    Returns:
        ChapterResponse with list of verses containing both languages

    Raises:
        HTTPException: 404 if no verses found, 500 on database error
    """
    try:
        # Normalize language code
        language_code = language.lower().replace(" ", "_").replace("-", "_")
        # Normalize book code - preserve case as stored
        normalized_book_code = book_code.strip()

        def read(conn: sqlite3.Connection):
            english_rows = conn.execute(
                "SELECT verse, english_text FROM bible_texts "
                "WHERE language_code = 'english' AND book_code = ? AND chapter = ? ORDER BY verse",
                (normalized_book_code, chapter),
            ).fetchall()
            target_rows = conn.execute(
                "SELECT verse, translated_text, human_verified FROM bible_texts "
                "WHERE language_code = ? AND book_code = ? AND chapter = ? ORDER BY verse",
                (language_code, normalized_book_code, chapter),
            ).fetchall()
            return english_rows, target_rows

        english_rows, target_rows = await run_db(read)

        english_verses = {verse: text or "" for verse, text in english_rows}

        verses = [
            VerseData(
                verse=verse_num,
                english_text=english_verses.get(verse_num, ""),
                translated_text=translated_text or "",
                human_verified=bool(human_verified),
            )
            for verse_num, translated_text, human_verified in target_rows
        ]

        # If no translation exists, fall back to English-only
        if not verses and english_verses:
            verses = [
                VerseData(
                    verse=verse_num,
                    english_text=text,
                    translated_text="",
                    human_verified=False,
                )
                for verse_num, text in sorted(english_verses.items())
            ]
            logger.info(
                f"No translation found for {language_code}/{normalized_book_code} ch.{chapter} "
                f"— serving English only ({len(verses)} verses)"
            )

        if not verses:
            raise HTTPException(
                status_code=404,
                detail=f"No verses found for {language}/{book_code} chapter {chapter}",
            )

        logger.info(
            f"Retrieved {len(verses)} verses for {language_code}/{normalized_book_code} chapter {chapter}"
        )

        return ChapterResponse(
            language_code=language_code,
            book_code=normalized_book_code,
            chapter=chapter,
            verses=verses,
            count=len(verses),
        )

    except HTTPException:
        raise
    except Exception as e:
        raise api_error(f"Fetch verses for {language}/{book_code}/{chapter}", e) from e


@router.patch(
    "/verses/{language}/{book_code}/{chapter}/{verse}/verify", response_model=VerifyVerseResponse
)
async def update_verse_verification(
    language: str = Path(..., description="Language code"),
    book_code: str = Path(..., description="Book code"),
    chapter: int = Path(..., ge=1, description="Chapter number"),
    verse: int = Path(..., ge=1, description="Verse number"),
    request: VerifyVerseRequest = ...,
) -> VerifyVerseResponse:
    """
    Update the human_verified status for a specific verse.

    Args:
        language: Target language code
        book_code: Bible book code
        chapter: Chapter number
        verse: Verse number
        request: Contains the new human_verified status

    Returns:
        VerifyVerseResponse confirming the update

    Raises:
        HTTPException: 404 if verse not found, 500 on database error
    """
    try:
        # Normalize language code
        language_code = language.lower().replace(" ", "_").replace("-", "_")
        normalized_book_code = book_code.strip()

        def verify(conn: sqlite3.Connection) -> bool:
            updated = conn.execute(
                "UPDATE bible_texts SET human_verified = ?, updated_at = ? "
                "WHERE language_code = ? AND book_code = ? AND chapter = ? AND verse = ?",
                (
                    int(request.human_verified),
                    utc_now_iso(),
                    language_code,
                    normalized_book_code,
                    chapter,
                    verse,
                ),
            ).rowcount
            if updated == 0:
                return False
            _recount_verified(conn, language_code)
            return True

        if not await run_db(verify, write=True):
            raise HTTPException(
                status_code=404, detail=f"Verse not found: {language}/{book_code} {chapter}:{verse}"
            )

        logger.info(
            f"Updated verification for {language_code}/{normalized_book_code} {chapter}:{verse} to {request.human_verified}"
        )

        # Schedule a debounced phrase_index rebuild. English short-circuits
        # inside schedule(); no-op for base language.
        await phrase_index_scheduler.schedule(language_code)

        return VerifyVerseResponse(
            success=True,
            language_code=language_code,
            book_code=normalized_book_code,
            chapter=chapter,
            verse=verse,
            human_verified=request.human_verified,
        )

    except HTTPException:
        raise
    except Exception as e:
        raise api_error(
            f"Update verification for {language}/{book_code} {chapter}:{verse}", e
        ) from e


@router.put(
    "/verses/{language}/{book_code}/{chapter}/{verse}", response_model=UpdateVerseTextResponse
)
async def update_verse_text(
    language: str = Path(..., description="Language code"),
    book_code: str = Path(..., description="Book code"),
    chapter: int = Path(..., ge=1, description="Chapter number"),
    verse: int = Path(..., ge=1, description="Verse number"),
    request: UpdateVerseTextRequest = ...,
) -> UpdateVerseTextResponse:
    """
    Update the translated text for a specific verse.

    Sets human_verified=True when text is non-empty; False when text is empty
    or whitespace-only (clearing a verse un-verifies it).

    Args:
        language: Target language code
        book_code: Bible book code
        chapter: Chapter number
        verse: Verse number
        request: Contains the new translated_text

    Returns:
        UpdateVerseTextResponse confirming the update

    Raises:
        HTTPException: 404 if the book code is not a known book (a missing verse is
            created), 500 on database error
    """
    try:
        # Normalize language code
        language_code = language.lower().replace(" ", "_").replace("-", "_")
        normalized_book_code = book_code.strip()

        raw_text = request.translated_text or ""
        normalized_text = raw_text.strip()
        is_cleared = normalized_text == ""
        stored_text = "" if is_cleared else raw_text
        human_verified = not is_cleared

        # A code outside the book list could never be read back through any
        # route, and the table's book_code CHECK would reject most of them.
        if normalized_book_code not in get_all_book_codes():
            raise HTTPException(status_code=404, detail=f"Unknown book code: {book_code}")

        now = utc_now_iso()

        def save(conn: sqlite3.Connection) -> None:
            # english_text is not named, so an existing verse keeps it and a new
            # one gets none. id and created_at are only used on insert.
            conn.execute(
                "INSERT INTO bible_texts (id, language_code, book_code, chapter, verse, "
                "translated_text, human_verified, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (language_code, book_code, chapter, verse) DO UPDATE SET "
                "translated_text = excluded.translated_text, "
                "human_verified = excluded.human_verified, updated_at = excluded.updated_at",
                (
                    str(uuid.uuid4()),
                    language_code,
                    normalized_book_code,
                    chapter,
                    verse,
                    stored_text,
                    int(human_verified),
                    now,
                    now,
                ),
            )
            _recount_verified(conn, language_code)

        await run_db(save, write=True)

        logger.info(f"Updated text for {language_code}/{normalized_book_code} {chapter}:{verse}")

        # Fire-and-forget word index rebuild (non-blocking)
        async def _rebuild():
            async with _rebuild_lock:
                try:
                    await build_word_index(language_code)
                except Exception as e:
                    logger.warning(f"Word index rebuild failed (non-fatal): {e}")

        rebuild_task = asyncio.create_task(_rebuild())
        _background_tasks.add(rebuild_task)
        rebuild_task.add_done_callback(_background_tasks.discard)

        # Schedule a debounced phrase_index rebuild. English short-circuits
        # inside schedule(); no-op for base language.
        await phrase_index_scheduler.schedule(language_code)

        return UpdateVerseTextResponse(
            success=True,
            language_code=language_code,
            book_code=normalized_book_code,
            chapter=chapter,
            verse=verse,
            translated_text=stored_text,
            human_verified=human_verified,
        )

    except HTTPException:
        raise
    except Exception as e:
        raise api_error(f"Update text for {language}/{book_code} {chapter}:{verse}", e) from e


class VerseSearchResult(BaseModel):
    """Single verse result from a cross-book text search."""

    book_code: str
    chapter: int
    verse: int
    english_text: str
    translated_text: str | None


class VerseSearchResponse(BaseModel):
    """Response for verse text search across all books."""

    results: list[VerseSearchResult]
    count: int
    query: str


@router.get("/verses/{language}/search", response_model=VerseSearchResponse)
async def search_bible_verses(
    language: str = Path(..., description="Language code (e.g., 'kope')"),
    q: str = Query(..., min_length=2, max_length=200, description="Search query"),
    limit: int = Query(50, ge=1, le=200, description="Max results to return"),
) -> VerseSearchResponse:
    """
    Search verse text across all books in both English and the target language.

    Selects the verse rows of English and of the target language, keeps the
    ones whose text contains the query after ``fold_for_search`` (case-folded,
    NFC-normalised; ``%``, ``_`` and ``[`` are ordinary characters), and merges
    the two sets by (book_code, chapter, verse) key, so a verse matching in both
    languages appears exactly once. Results are in canonical book order, then
    chapter and verse, and the limit is applied to the merged output.

    Returns 200 with empty results for no matches — never 404.
    """
    try:
        # Inline normalization — matches every other handler in this file
        language_code = language.lower().replace(" ", "_").replace("-", "_")

        folded_query = fold_for_search(q)

        def read(conn: sqlite3.Connection):
            english_rows = conn.execute(
                "SELECT book_code, chapter, verse, english_text FROM bible_texts "
                "WHERE language_code = 'english'"
            ).fetchall()
            target_rows = conn.execute(
                "SELECT book_code, chapter, verse, translated_text FROM bible_texts "
                "WHERE language_code = ?",
                (language_code,),
            ).fetchall()
            return english_rows, target_rows

        english_rows, target_rows = await run_db(read)

        # Merge by (book_code, chapter, verse). Each side keeps only its own
        # text: an English match has no translated_text, and a target-only match
        # has no English text.
        results: dict[tuple[str, int, int], dict] = {}

        for book_code, chapter, verse, text in english_rows:
            if folded_query in fold_for_search(text or ""):
                results[(book_code, chapter, verse)] = {
                    "book_code": book_code,
                    "chapter": chapter,
                    "verse": verse,
                    "english_text": text or "",
                    "translated_text": None,
                }

        for book_code, chapter, verse, text in target_rows:
            if folded_query not in fold_for_search(text or ""):
                continue
            entry = results.setdefault(
                (book_code, chapter, verse),
                {
                    "book_code": book_code,
                    "chapter": chapter,
                    "verse": verse,
                    "english_text": "",
                    "translated_text": None,
                },
            )
            entry["translated_text"] = text

        # Canonical book order, not the alphabetical order SQL would give.
        book_order = {code: position for position, code in enumerate(get_all_book_codes())}
        ordered = sorted(
            results.values(),
            key=lambda r: (book_order.get(r["book_code"], 999), r["chapter"], r["verse"]),
        )
        merged = [VerseSearchResult(**entry) for entry in ordered[:limit]]
        return VerseSearchResponse(results=merged, count=len(merged), query=q)

    except Exception as e:
        raise api_error(f"Search verses for {language}", e) from e
