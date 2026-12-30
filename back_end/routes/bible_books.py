# bible_books.py
"""
Bible books endpoint for retrieving book structure by language.

Returns the list of Bible books with chapter/verse counts for a specific language.
"""

import json
import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Path

from db_connector.sqlite_connection import run_db
from shared.chat_config import load_config
from utils.bible_generator.chapter_verse_numbers import BIBLE_CHAPTER_VERSES
from utils.usfm_parser.usfm_book_codes import BOOK_CODE_TO_USFM, USFM_BOOK_DATA, get_all_book_codes

from .dependencies import api_error

router = APIRouter()
logger = logging.getLogger(__name__)

_BOOK_KEYS = ("book_name", "book_code", "total_chapters", "total_verses", "translation_status")
_METADATA_KEYS = ("testament", "canonical_order")


def _project(document: dict, keys: tuple[str, ...]) -> dict:
    """
    Keep the listed top-level keys and only ``testament`` / ``canonical_order``
    inside ``metadata`` (each only when present), as the API has always returned.
    """
    projected = {key: document[key] for key in keys if key in document}
    metadata = document.get("metadata")
    if isinstance(metadata, dict):
        projected["metadata"] = {key: metadata[key] for key in _METADATA_KEYS if key in metadata}
    return projected


def _read_books(conn, language_code: str) -> tuple[list[dict], list[dict], list[dict]]:
    """
    Read the language's bible_books documents, the books derived from its verse
    rows (only when it has no documents) and the English documents.
    """
    documents_sql = (
        "SELECT data FROM bible_books WHERE language_code = ? ORDER BY canonical_order, book_code"
    )
    documents = [json.loads(row[0]) for row in conn.execute(documents_sql, (language_code,))]

    derived: list[dict] = []
    if not documents:
        derived_rows = conn.execute(
            "SELECT book_code, COUNT(*), COUNT(DISTINCT chapter) FROM bible_texts "
            "WHERE language_code = ? GROUP BY book_code",
            (language_code,),
        ).fetchall()
        derived = [
            {
                "book_code": book_code,
                "book_name": book_code,  # Use code as display name
                "total_chapters": chapters,
                "total_verses": verses,
                "translation_status": "imported",
            }
            for book_code, verses, chapters in derived_rows
        ]

    english = [json.loads(row[0]) for row in conn.execute(documents_sql, ("english",))]
    return documents, derived, english


@router.get("/bible-books/{language}", response_model=dict[str, Any])
async def get_bible_books(
    language: str = Path(..., description="Language code (e.g., 'english', 'kope')"),
) -> dict[str, Any]:
    """
    Get all Bible books for a specific language.

    Args:
        language: Language code to filter by (case-insensitive)

    Returns:
        dict: Contains:
            - language (str): The queried language code
            - books (list): List of book objects with:
                - book_name (str): Display name
                - book_code (str): Normalized code
                - total_chapters (int): Number of chapters
                - total_verses (int): Total verse count
                - translation_status (str): Progress status
            - count (int): Total number of book documents

    Raises:
        HTTPException: 404 if no books found, 500 on database error
    """
    try:
        # Normalize language code
        language_code = language.lower().replace(" ", "_").replace("-", "_")

        documents, derived, english_documents = await run_db(
            lambda conn: _read_books(conn, language_code)
        )
        books = [_project(document, _BOOK_KEYS) for document in documents]

        # If no books in bible_books, derive structure from the verse rows
        if not books:
            logger.info(f"No bible_books entries for {language_code}, deriving from bible_texts...")

            books = derived

            # Sort by canonical order (Genesis → Revelation)
            canonical_order_for_sort = get_all_book_codes()
            order_map = {code: i for i, code in enumerate(canonical_order_for_sort)}
            books.sort(key=lambda b: order_map.get(b.get("book_code", ""), 999))

            if books:
                logger.info(f"Derived {len(books)} books from bible_texts for {language_code}")
            else:
                logger.warning(
                    f"No Bible data found for language: {language_code} — will fill from English"
                )
        else:
            logger.info(f"Retrieved {len(books)} Bible books for language: {language_code}")

        # --- English fill: always return 66 books ---

        # English books are the canonical source for any gaps
        english_books = {
            doc["book_code"]: _project(doc, _BOOK_KEYS[:4]) for doc in english_documents
        }

        # Mark all language books found above with has_data: True
        lang_books = {}
        for b in books:
            b["has_data"] = True
            lang_books[b["book_code"]] = b

        # Walk canonical order, filling gaps from English
        canonical_order = get_all_book_codes()
        dev = load_config().get("dev_features", {})
        if not dev.get("book_of_enoch"):
            canonical_order = [c for c in canonical_order if c != "1_enoch"]
        merged = []
        for book_code in canonical_order:
            if book_code in lang_books:
                merged.append(lang_books[book_code])
            elif book_code in english_books:
                eng = english_books[book_code]
                merged.append(
                    {
                        "book_code": book_code,
                        "book_name": eng["book_name"],
                        "total_chapters": eng["total_chapters"],
                        "total_verses": eng["total_verses"],
                        "translation_status": "not_started",
                        "metadata": eng.get("metadata", {}),
                        "has_data": False,
                    }
                )

        # Edge case: English bible_books also empty (unlikely dev-only scenario)
        if not english_books:
            logger.warning("English bible_books not found — using USFM display names as fallback")
            order_map = {code: i + 1 for i, code in enumerate(canonical_order)}
            for book_code in canonical_order:
                if book_code not in lang_books:
                    usfm_code = BOOK_CODE_TO_USFM.get(book_code, "")
                    display_name = USFM_BOOK_DATA.get(usfm_code, (book_code, book_code))[1]
                    total_chapters = len(BIBLE_CHAPTER_VERSES.get(display_name, []))
                    total_verses = sum(v for _, v in BIBLE_CHAPTER_VERSES.get(display_name, []))
                    canonical_pos = order_map.get(book_code, 999)
                    merged.append(
                        {
                            "book_code": book_code,
                            "book_name": display_name,
                            "total_chapters": total_chapters,
                            "total_verses": total_verses,
                            "translation_status": "not_started",
                            "metadata": {
                                "testament": "old" if canonical_pos <= 39 else "new",
                                "canonical_order": canonical_pos,
                            },
                            "has_data": False,
                        }
                    )

        return {"language": language_code, "books": merged, "count": len(merged)}

    except HTTPException:
        raise
    except Exception as e:
        raise api_error(f"Retrieve Bible books for {language}", e) from e
