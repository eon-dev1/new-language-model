"""
Context assembly for chat endpoint.

Given the user's current app view, reads the relevant data from SQLite
and constructs a context block describing what the user is looking at.

This module has NO knowledge of system prompts or LLM instructions.
It only assembles data. The chat endpoint combines this with the
system prompt from shared/system_prompt.py.
"""

import json
import logging
import sqlite3

from db_connector.sqlite_connection import run_db

logger = logging.getLogger(__name__)

# Approximate char budget for assembled context (~25K tokens)
MAX_CONTEXT_CHARS = 100_000


async def assemble_context(
    language_code: str | None = None,
    book_code: str | None = None,
    chapter: int | None = None,
    view: str | None = None,
) -> str:
    """
    Build a data context block from SQLite based on the user's current view.

    Args:
        language_code: Current language (if any)
        book_code: Current book (if in bible_reader)
        chapter: Current chapter (if in bible_reader)
        view: Current view ('bible_reader', 'dictionary', 'grammar', or None)

    Returns:
        Context string describing the user's current data, or empty string.
    """
    if not language_code:
        return ""

    parts = []

    lang_meta = await _get_language_metadata(language_code)
    if lang_meta:
        parts.append(lang_meta)

    if view == "bible_reader" and book_code and chapter:
        bible_ctx = await _get_bible_context(language_code, book_code, chapter)
        if bible_ctx:
            parts.append(bible_ctx)

    elif view == "dictionary":
        dict_ctx = await _get_dictionary_context(language_code)
        if dict_ctx:
            parts.append(dict_ctx)

    elif view == "grammar":
        grammar_ctx = await _get_grammar_context(language_code)
        if grammar_ctx:
            parts.append(grammar_ctx)

    if not parts:
        return ""

    result = "\n\n".join(parts)
    if len(result) > MAX_CONTEXT_CHARS:
        result = result[:MAX_CONTEXT_CHARS] + "\n\n[Context truncated due to length]"

    return result


async def _get_language_metadata(language_code: str) -> str | None:
    try:

        def read(conn: sqlite3.Connection) -> str | None:
            row = conn.execute(
                "SELECT data FROM languages WHERE language_code = ?", (language_code.lower(),)
            ).fetchone()
            return None if row is None else row[0]

        data = await run_db(read)
        if data is None:
            return None
        doc = json.loads(data)

        name = doc.get("language_name", language_code)
        status = doc.get("status", "unknown")
        stats = doc.get("translation_stats", {})

        lines = [f"## Current Language: {name} ({language_code})", f"Status: {status}"]

        verses_translated = stats.get("verses_translated", 0)
        verses_verified = stats.get("verses_verified", 0)
        books_completed = stats.get("books_completed", 0)
        books_started = stats.get("books_started", 0)

        if books_started > 0:
            lines.append(f"Books: {books_started} started, {books_completed} completed")
        if verses_translated > 0:
            lines.append(f"Verses: {verses_translated} translated, {verses_verified} verified")

        return "\n".join(lines)
    except Exception as e:
        logger.warning(f"Failed to get language metadata: {e}")
        return None


async def _get_bible_context(language_code: str, book_code: str, chapter: int) -> str | None:
    try:
        target_code = language_code.lower()

        def read(conn: sqlite3.Connection) -> tuple[list[tuple], list[tuple]]:
            english_verses = conn.execute(
                "SELECT verse, english_text FROM bible_texts "
                "WHERE language_code = 'english' AND book_code = ? AND chapter = ? "
                "ORDER BY verse",
                (book_code, chapter),
            ).fetchall()
            target_verses = conn.execute(
                "SELECT verse, english_text, translated_text FROM bible_texts "
                "WHERE language_code = ? AND book_code = ? AND chapter = ? "
                "ORDER BY verse",
                (target_code, book_code, chapter),
            ).fetchall()
            return english_verses, target_verses

        english_verses, target_verses = await run_db(read)

        if not english_verses and not target_verses:
            return None

        # English rows keep their text in english_text; every other language keeps its
        # own text in translated_text (the same rule the bible tools apply).
        target_map = {
            verse: (english_text if target_code == "english" else translated_text) or ""
            for verse, english_text, translated_text in target_verses
        }

        lines = [f"## Current View: {book_code.replace('_', ' ').title()} Chapter {chapter}"]

        for verse_num, english_text in english_verses:
            target_text = target_map.get(verse_num) or "[not yet translated]"

            lines.append(f"v{verse_num} EN: {english_text or ''}")
            lines.append(f"v{verse_num} {language_code.upper()}: {target_text}")

        return "\n".join(lines)
    except Exception as e:
        logger.warning(f"Failed to get bible context: {e}")
        return None


async def _get_dictionary_context(language_code: str) -> str | None:
    try:
        target_code = language_code.lower()

        def read(conn: sqlite3.Connection) -> tuple[list[tuple], int]:
            sample = conn.execute(
                "SELECT e.word, e.definition, e.part_of_speech FROM entries e "
                "JOIN dictionaries d ON d.id = e.dictionary_id "
                "WHERE d.language_code = ? ORDER BY e.word LIMIT 50",
                (target_code,),
            ).fetchall()
            total = conn.execute(
                "SELECT COUNT(*) FROM entries e "
                "JOIN dictionaries d ON d.id = e.dictionary_id WHERE d.language_code = ?",
                (target_code,),
            ).fetchone()[0]
            return sample, total

        sample, total = await run_db(read)
        if not sample:
            return None

        lines = [f"## Dictionary Sample ({len(sample)} of {total} entries)"]
        for word, definition, part_of_speech in sample:
            lines.append(f"- {word} ({part_of_speech or ''}): {definition or ''}")

        return "\n".join(lines)
    except Exception as e:
        logger.warning(f"Failed to get dictionary context: {e}")
        return None


async def _get_grammar_context(language_code: str) -> str | None:
    try:

        def read(conn: sqlite3.Connection) -> str | None:
            row = conn.execute(
                "SELECT data FROM grammar_systems WHERE language_code = ?",
                (language_code.lower(),),
            ).fetchone()
            return None if row is None else row[0]

        data = await run_db(read)
        if data is None:
            return None
        doc = json.loads(data)

        categories = doc.get("categories", {})
        if not categories:
            return None

        lines = ["## Grammar System Summary"]

        for cat_name, cat_data in categories.items():
            if not isinstance(cat_data, dict):
                continue

            desc = cat_data.get("description", "")
            subcats = cat_data.get("subcategories", [])

            if desc or subcats:
                lines.append(f"\n### {cat_name.title()}")
                if desc:
                    lines.append(desc[:500])
                if subcats:
                    for sc in subcats[:5]:
                        sc_name = sc.get("name", "") if isinstance(sc, dict) else str(sc)
                        lines.append(f"  - {sc_name}")

        return "\n".join(lines) if len(lines) > 1 else None
    except Exception as e:
        logger.warning(f"Failed to get grammar context: {e}")
        return None
