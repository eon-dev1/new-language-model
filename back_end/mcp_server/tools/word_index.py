"""
Word index tools for MCP server.

Tools:
- get_word_index: Look up a word's occurrences and statistics
- get_words_not_in_dictionary: Find frequent words missing from the dictionary
- get_word_frequency_list: Top N words by frequency

``in_dictionary`` is not stored in the index: every query computes it from the
language's dictionary entries, so it reflects dictionary edits immediately and
no writer has to keep it in sync. Index words and dictionary words are both in
``normalize_word`` form, so the match is exact equality.
"""

import json
import sqlite3
from typing import Any

from db_connector.sqlite_connection import run_db
from mcp_server.tools.base import (
    ToolError,
    error_response,
    validate_language,
)
from shared.storage_conventions import normalize_word

DEFAULT_NOT_IN_DICTIONARY_LIMIT = 100
DEFAULT_FREQUENCY_TOP_N = 500

# Each query below computes in_dictionary with the same EXISTS subquery:
# whether word_index row ``w`` has an entry in its own language's
# dictionary. It probes the dictionaries UNIQUE(language_code) and the
# entries primary key. The language_code correlation matters: the same word
# in another language's dictionary does not count.


async def get_word_index(
    language_code: str,
    word: str,
    include_occurrences: bool = True,
    max_occurrences: int = 50,
) -> dict[str, Any]:
    """
    Look up a word in the word index.

    Args:
        language_code: Language code (e.g., 'bughotu')
        word: Word to look up (case-insensitive)
        include_occurrences: Whether to include occurrence details (default True)
        max_occurrences: Max occurrences to return (default 50)

    Returns:
        Word statistics and occurrence locations
    """
    try:
        await validate_language(language_code)
    except ToolError as e:
        return error_response(e)
    language_code = language_code.lower()
    word_normalized = normalize_word(word)

    row = await run_db(
        lambda conn: conn.execute(
            "SELECT w.word, w.language_code, w.total_count, w.book_count, w.chapter_count, "
            "EXISTS (SELECT 1 FROM entries e JOIN dictionaries d ON d.id = e.dictionary_id "
            "WHERE d.language_code = w.language_code AND e.word = w.word), "
            "w.first_seen, w.occurrences FROM word_index w "
            "WHERE w.language_code = ? AND w.word = ?",
            (language_code, word_normalized),
        ).fetchone()
    )

    if row is None:
        return {
            "word": word_normalized,
            "language_code": language_code,
            "total_count": 0,
            "book_count": 0,
            "chapter_count": 0,
            "in_dictionary": False,
            "first_seen": None,
            "occurrences": [],
            "message": "Word not found in index. It may not appear in the corpus, or the index may need rebuilding.",
        }

    (
        stored_word,
        stored_language,
        total_count,
        book_count,
        chapter_count,
        in_dictionary,
        first_seen,
        occurrences_json,
    ) = row
    result: dict[str, Any] = {
        "word": stored_word,
        "language_code": stored_language,
        "total_count": total_count,
        "book_count": book_count,
        "chapter_count": chapter_count,
        "in_dictionary": bool(in_dictionary),
        "first_seen": json.loads(first_seen),
    }

    if include_occurrences:
        occurrences = json.loads(occurrences_json)
        result["occurrences"] = occurrences[:max_occurrences]
        result["occurrences_returned"] = min(len(occurrences), max_occurrences)
    else:
        result["occurrences"] = []
        result["occurrences_returned"] = 0

    return result


async def get_words_not_in_dictionary(
    language_code: str,
    min_frequency: int = 3,
    limit: int = DEFAULT_NOT_IN_DICTIONARY_LIMIT,
) -> dict[str, Any]:
    """
    Find words appearing frequently in the corpus but missing from the dictionary.

    Args:
        language_code: Language code
        min_frequency: Minimum occurrence count to include (default 3)
        limit: Maximum results to return (default 100; a value below 1 means the default)

    Returns:
        List of words sorted by frequency (descending, ties by word), with counts
    """
    try:
        await validate_language(language_code)
    except ToolError as e:
        return error_response(e)
    language_code = language_code.lower()
    if limit < 1:
        limit = DEFAULT_NOT_IN_DICTIONARY_LIMIT

    def read(conn: sqlite3.Connection) -> list[tuple]:
        return conn.execute(
            "SELECT w.word, w.total_count, w.book_count, w.first_seen FROM word_index w "
            "WHERE w.language_code = ? AND w.total_count >= ? AND NOT EXISTS "
            "(SELECT 1 FROM entries e JOIN dictionaries d ON d.id = e.dictionary_id "
            "WHERE d.language_code = w.language_code AND e.word = w.word) "
            "ORDER BY w.total_count DESC, w.word LIMIT ?",
            (language_code, min_frequency, limit),
        ).fetchall()

    rows = await run_db(read)

    words = [
        {
            "word": word,
            "total_count": total_count,
            "book_count": book_count,
            "first_seen": json.loads(first_seen),
        }
        for word, total_count, book_count, first_seen in rows
    ]

    return {
        "language_code": language_code,
        "min_frequency": min_frequency,
        "words": words,
        "count": len(words),
    }


async def get_word_frequency_list(
    language_code: str,
    top_n: int = DEFAULT_FREQUENCY_TOP_N,
) -> dict[str, Any]:
    """
    Get the top N most frequent words in the corpus.

    Args:
        language_code: Language code
        top_n: Number of words to return (default 500; a value below 1 means the default)

    Returns:
        List of words sorted by frequency (descending, ties by word)
    """
    try:
        await validate_language(language_code)
    except ToolError as e:
        return error_response(e)
    language_code = language_code.lower()
    if top_n < 1:
        top_n = DEFAULT_FREQUENCY_TOP_N

    def read(conn: sqlite3.Connection) -> list[tuple]:
        return conn.execute(
            "SELECT w.word, w.total_count, w.book_count, w.chapter_count, "
            "EXISTS (SELECT 1 FROM entries e JOIN dictionaries d ON d.id = e.dictionary_id "
            "WHERE d.language_code = w.language_code AND e.word = w.word) "
            "FROM word_index w WHERE w.language_code = ? "
            "ORDER BY w.total_count DESC, w.word LIMIT ?",
            (language_code, top_n),
        ).fetchall()

    rows = await run_db(read)

    words = [
        {
            "word": word,
            "total_count": total_count,
            "book_count": book_count,
            "chapter_count": chapter_count,
            "in_dictionary": bool(in_dictionary),
        }
        for word, total_count, book_count, chapter_count, in_dictionary in rows
    ]

    return {
        "language_code": language_code,
        "top_n": top_n,
        "words": words,
        "count": len(words),
    }
