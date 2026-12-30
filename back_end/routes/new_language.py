# new_language.py
"""
Endpoint to create a new language dataset.

Creates rows for a specified language in one transaction:
- Language metadata in the 'languages' table
- Bible books structure in the 'bible_books' table (one per book)
- Dictionary setup in the 'dictionaries' table (one per language)
- Grammar framework in the 'grammar_systems' table (one per language)

Every step inserts nothing when its row already exists, so a repeated call
changes nothing but the language's ``updated_at`` and ``status``.
"""

import json
import logging
import re
import sqlite3
import uuid

from fastapi import APIRouter, HTTPException

from db_connector.sqlite_connection import run_db
from shared.storage_conventions import utc_now_iso
from utils.bible_generator.chapter_verse_numbers import (
    BIBLE_CHAPTER_VERSES,
    get_all_books,
    get_chapters_for_book,
)

from .dependencies import api_error
from .dictionary import get_or_create_dictionary_id

router = APIRouter()
logger = logging.getLogger(__name__)


def _grammar_document(language: str, language_code: str, now: str) -> dict:
    """The empty grammar framework stored for a new language."""
    return {
        "language_code": language_code,
        "language_name": language,
        "grammar_system_name": f"{language} Grammar System",
        "created_at": now,
        "categories": {
            "phonology": {
                "description": "Sound system and pronunciation rules",
                "subcategories": ["consonants", "vowels", "tone", "stress", "phonotactics"],
                "notes": [],
                "examples": [],
                "ai_confidence": None,
                "human_verified": False,
            },
            "morphology": {
                "description": "Word structure and formation",
                "subcategories": [
                    "noun_morphology",
                    "verb_morphology",
                    "adjective_morphology",
                    "derivation",
                ],
                "notes": [],
                "examples": [],
                "ai_confidence": None,
                "human_verified": False,
            },
            "syntax": {
                "description": "Sentence structure and word order",
                "subcategories": [
                    "word_order",
                    "clause_structure",
                    "phrase_structure",
                    "agreement",
                ],
                "notes": [],
                "examples": [],
                "ai_confidence": None,
                "human_verified": False,
            },
            "semantics": {
                "description": "Meaning and interpretation",
                "subcategories": [
                    "lexical_semantics",
                    "compositional_semantics",
                    "pragmatics",
                ],
                "notes": [],
                "examples": [],
                "ai_confidence": None,
                "human_verified": False,
            },
            "discourse": {
                "description": "Text-level organization and coherence",
                "subcategories": [
                    "paragraph_structure",
                    "narrative_patterns",
                    "discourse_markers",
                ],
                "notes": [],
                "examples": [],
                "ai_confidence": None,
                "human_verified": False,
            },
        },
        "metadata": {
            "version": "1.0",
            "status": "active",
            "description": f"Comprehensive grammar system for {language}",
        },
    }


@router.post("/new-language", response_model=dict[str, str])
async def create_new_language(language: str):
    """
    Create a new language dataset for biblical translation work.

    This endpoint creates the rows a new language needs, in one transaction:
    - Language metadata row
    - Bible book structure rows (one per book)
    - Dictionary row (one per language)
    - Grammar system framework (one per language)

    Args:
        language (str): The language name (e.g., 'Kope').

    Returns:
        dict: A success message with details of the tables and rows created.

    Raises:
        HTTPException: 400 if invalid language name, 500 on failure.
    """
    if not re.fullmatch(r"^[a-zA-Z0-9_ -]+$", language):
        logger.warning(f"Invalid language name attempted: {language}")
        raise HTTPException(
            status_code=400,
            detail="Invalid language name. Use alphanumeric, spaces, hyphens, or underscores only.",
        )

    language_code = language.lower().replace(" ", "_").replace("-", "_")
    is_english = language_code == "english"
    logger.info(
        f"Initiating setup for language: {language}, code: {language_code}, is_english: {is_english}"
    )

    try:
        # Get Bible books data
        books = get_all_books()
        if not books:
            raise ValueError("Failed to retrieve Bible book names")

        def create(conn: sqlite3.Connection) -> int:
            now = utc_now_iso()

            # 1. Language metadata. A language that exists only gets a fresh
            # updated_at and status, and does not count as created.
            language_doc = {
                "language_name": language,
                "language_code": language_code,
                "is_base_language": is_english,
                "created_at": now,
                "status": "active",
                "bible_books_count": len(books),
                "translation_stats": {
                    "books_started": 0,
                    "books_completed": 0,
                    "verses_translated": 0,
                    "verses_verified": 0,
                    "last_updated": None,
                },
                "total_verses": sum(
                    sum(verses for _, verses in BIBLE_CHAPTER_VERSES[book]) for book in books
                ),
                "metadata": {
                    "creator": "nlm_fastapi_endpoint",
                    "version": "1.0",
                    "description": f"Biblical translation project for {language}",
                },
            }
            language_inserted = conn.execute(
                "INSERT INTO languages (id, data) VALUES (?, ?) "
                "ON CONFLICT (language_code) DO NOTHING",
                (str(uuid.uuid4()), json.dumps(language_doc)),
            ).rowcount
            if language_inserted == 0:
                logger.info(f"Language {language} already exists, updating metadata")
                conn.execute(
                    "UPDATE languages SET data = json_set(data, '$.updated_at', ?, '$.status', ?) "
                    "WHERE language_code = ?",
                    (now, "active", language_code),
                )

            # The steps below only insert, and every insert does nothing on
            # conflict, so the change in total_changes is the number of rows added.
            changes_before = conn.total_changes

            # 2. Bible books structure (one per book)
            book_rows = []
            for book_name in books:
                if book_name not in BIBLE_CHAPTER_VERSES:
                    logger.warning(f"Chapter/verse data not found for book: {book_name}")
                    continue

                book_code = book_name.lower().replace(" ", "_")
                book_doc = {
                    "language_code": language_code,
                    "language_name": language,
                    "book_name": book_name,
                    "book_code": book_code,
                    "total_chapters": len(BIBLE_CHAPTER_VERSES[book_name]),
                    "total_verses": sum(verses for _, verses in BIBLE_CHAPTER_VERSES[book_name]),
                    "chapters": [
                        {"chapter": chapter_num, "verse_count": verse_count}
                        for chapter_num, verse_count in get_chapters_for_book(book_name)
                    ],
                    "created_at": now,
                    "translation_status": "not_started",
                    "metadata": {
                        "testament": "old" if books.index(book_name) < 39 else "new",
                        "canonical_order": books.index(book_name) + 1,
                    },
                }
                book_rows.append((str(uuid.uuid4()), json.dumps(book_doc)))
            conn.executemany(
                "INSERT INTO bible_books (id, data) VALUES (?, ?) "
                "ON CONFLICT (language_code, book_code) DO NOTHING",
                book_rows,
            )
            logger.info(f"Ensured {len(book_rows)} Bible book rows for {language}")

            # 3. Dictionary (one per language)
            get_or_create_dictionary_id(conn, language_code, now)

            # 4. Grammar system framework (one per language)
            conn.execute(
                "INSERT INTO grammar_systems (id, data) VALUES (?, ?) "
                "ON CONFLICT (language_code) DO NOTHING",
                (str(uuid.uuid4()), json.dumps(_grammar_document(language, language_code, now))),
            )

            return language_inserted + conn.total_changes - changes_before

        documents_created = await run_db(create, write=True)

        return {
            "success": "true",
            "message": f"Successfully created the dataset for language '{language}'",
            "language_code": language_code,
            "is_base_language": str(is_english),
            "documents_created": str(documents_created),
            "collections_touched": str(
                ["languages", "bible_books", "dictionaries", "grammar_systems"]
            ),
            "bible_books_count": str(len(books)),
            "total_verses_framework": str(
                sum(
                    sum(verses for _, verses in BIBLE_CHAPTER_VERSES[book])
                    for book in books
                    if book in BIBLE_CHAPTER_VERSES
                )
            ),
        }

    except Exception as e:
        raise api_error(f"Create language '{language}'", e) from e
