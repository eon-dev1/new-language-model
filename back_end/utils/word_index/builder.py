"""
Word index builder.

Builds or rebuilds the ``word_index`` rows for a language from its
``bible_texts`` rows: every verse is tokenized, and each distinct word gets one
row with its counts, its first occurrence and a capped sample of occurrences.

Whether a word has a dictionary entry is not part of the index; the word-index
tools compute it on read from the dictionary's entries.

Safe to run while the backend is active: the rebuild replaces a language's
rows in one transaction. Two rebuilds of the same language that overlap may
leave the older result until the next rebuild, because each reads in one
transaction and writes in another.

Usage as CLI:
    python -m utils.word_index.builder --language bughotu
"""

import json
import logging
import sqlite3
import time
from pathlib import Path
from typing import Any

from db_connector.sqlite_connection import run_db
from shared.storage_conventions import utc_now_iso
from utils.word_index.tokenizer import tokenize_verse

logger = logging.getLogger(__name__)

# Cap on stored occurrences per word. total_count still reflects the true
# count; occurrences is a sample. Without the cap the English index alone
# would store every token position in the Bible.
MAX_OCCURRENCES = 1000

# Verse order is alphabetical by book_code (1_chronicles, 1_corinthians, ...),
# not canonical book order, so first_seen and the occurrence sample start
# there. The base language's text is in english_text; every other language's
# is in translated_text.
_BASE_VERSES_SQL = (
    "SELECT book_code, chapter, verse, english_text FROM bible_texts "
    "WHERE language_code = ? ORDER BY book_code, chapter, verse"
)
_TARGET_VERSES_SQL = (
    "SELECT book_code, chapter, verse, translated_text FROM bible_texts "
    "WHERE language_code = ? ORDER BY book_code, chapter, verse"
)

_INSERT_SQL = (
    "INSERT INTO word_index (language_code, word, total_count, book_count, chapter_count, "
    "occurrences, first_seen, last_rebuilt) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
)


def is_base_language(conn: sqlite3.Connection, language_code: str) -> bool:
    """Whether ``language_code`` is the base language. A missing language is not."""
    row = conn.execute(
        "SELECT json_extract(data, '$.is_base_language') FROM languages WHERE language_code = ?",
        (language_code,),
    ).fetchone()
    return bool(row and row[0])


def _compute_rows(conn: sqlite3.Connection, language_code: str) -> tuple[list[tuple], int]:
    """
    Read the language's verses and return its index rows, ready to insert.

    Tokenizing and JSON serialization run here, inside the read call, so they
    stay off the event loop and the later write call holds the write lock only
    for the delete and the inserts.
    """
    sql = _BASE_VERSES_SQL if is_base_language(conn, language_code) else _TARGET_VERSES_SQL

    word_data: dict[str, dict[str, Any]] = {}
    verses_processed = 0

    for book_code, chapter, verse, text in conn.execute(sql, (language_code,)):
        if not text or not text.strip():
            continue

        verses_processed += 1
        tokens = tokenize_verse(text)

        for position, word in enumerate(tokens):
            if word not in word_data:
                word_data[word] = {
                    "total_count": 0,
                    "books": set(),
                    "chapters": set(),
                    "occurrences": [],
                    "first_seen": {
                        "book_code": book_code,
                        "chapter": chapter,
                        "verse": verse,
                    },
                }

            wd = word_data[word]
            wd["total_count"] += 1
            wd["books"].add(book_code)
            wd["chapters"].add(f"{book_code}:{chapter}")

            # Cap occurrences (the first N in verse order)
            if len(wd["occurrences"]) < MAX_OCCURRENCES:
                # Context snippet: 5-word window centered on this word
                start_idx = max(0, position - 2)
                end_idx = min(len(tokens), position + 3)
                snippet_words = tokens[start_idx:end_idx]
                prefix = "..." if start_idx > 0 else ""
                suffix = "..." if end_idx < len(tokens) else ""
                snippet = f"{prefix}{' '.join(snippet_words)}{suffix}"

                wd["occurrences"].append(
                    {
                        "book_code": book_code,
                        "chapter": chapter,
                        "verse": verse,
                        "position": position,
                        "context_snippet": snippet,
                    }
                )

    now = utc_now_iso()
    rows = [
        (
            language_code,
            word,
            wd["total_count"],
            len(wd["books"]),
            len(wd["chapters"]),
            json.dumps(wd["occurrences"], ensure_ascii=False),
            json.dumps(wd["first_seen"], ensure_ascii=False),
            now,
        )
        for word, wd in word_data.items()
    ]
    return rows, verses_processed


async def build_word_index(language_code: str, db_path: Path | None = None) -> dict[str, Any]:
    """
    Full rebuild of word_index for a language.

    Reads and computes in one ``run_db`` call, then replaces the language's
    rows (delete, then insert) in one ``write=True`` call, so a failed insert
    leaves the previous index in place.

    Args:
        language_code: Language to index (lowercased here)
        db_path: Database file; the default database when None

    Returns:
        {words_indexed: int, verses_processed: int, duration_ms: int}
    """
    start = time.monotonic()
    language_code = language_code.lower()

    rows, verses_processed = await run_db(lambda conn: _compute_rows(conn, language_code), db_path)

    def replace_rows(conn: sqlite3.Connection) -> None:
        conn.execute("DELETE FROM word_index WHERE language_code = ?", (language_code,))
        conn.executemany(_INSERT_SQL, rows)

    await run_db(replace_rows, db_path, write=True)

    duration_ms = int((time.monotonic() - start) * 1000)

    logger.info(f"word_index: {language_code} — {len(rows)} words from {verses_processed} verses")

    return {
        "words_indexed": len(rows),
        "verses_processed": verses_processed,
        "duration_ms": duration_ms,
    }


# =============================================================================
# CLI entry point
# =============================================================================

if __name__ == "__main__":
    import argparse
    import asyncio
    import sys

    # Add back_end to path for imports
    sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent.parent.parent))

    parser = argparse.ArgumentParser(description="Build word index for a language")
    parser.add_argument("--language", required=True, help="Language code (e.g., bughotu)")
    args = parser.parse_args()

    result = asyncio.run(build_word_index(args.language))
    print(
        f"Done: {result['words_indexed']} words from "
        f"{result['verses_processed']} verses in {result['duration_ms']}ms"
    )
