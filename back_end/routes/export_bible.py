# export_bible.py
"""
USFM Bible export endpoint.

Exports translation data for a selected language to USFM files,
one file per book, written directly to a user-specified directory.
"""

import asyncio
import json
import logging
import re
import sqlite3
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from db_connector.sqlite_connection import run_db
from utils.usfm_parser.usfm_book_codes import USFM_BOOK_DATA

from .dependencies import api_error, resolve_writable_dir

logger = logging.getLogger(__name__)
router = APIRouter()

# Build reverse map: db_book_code → (usfm_code, display_name, canonical_order)
_BOOK_EXPORT_MAP: dict[str, tuple[str, str, int]] = {
    db_code: (usfm_code, display_name, order + 1)
    for order, (usfm_code, (db_code, display_name)) in enumerate(USFM_BOOK_DATA.items())
}


def _build_usfm_content(
    book_code: str,
    verses: list,
    book_name: str,
    lang_name: str,
) -> list[str]:
    """
    Build USFM content lines for a single book.

    Returns list[str] — caller joins with '\\n'.join(lines) before writing.
    Verses with None/empty translated_text are skipped.
    \\c/\\p markers are emitted lazily — only before the first non-empty verse
    in each chapter, preventing orphaned chapter markers.
    """
    entry = _BOOK_EXPORT_MAP.get(book_code)
    if entry is None:
        return []

    usfm_code, display_name, _ = entry
    resolved_name = book_name or display_name

    lines: list[str] = [
        f"\\id {usfm_code} {lang_name}",
        "\\ide UTF-8",
        f"\\h {resolved_name}",
        f"\\toc1 {resolved_name}",
        f"\\toc2 {resolved_name}",
        f"\\toc3 {usfm_code}",
        f"\\mt1 {resolved_name}",
    ]

    current_chapter = None
    for doc in verses:
        text = doc.get("translated_text")
        if not text:
            continue
        if doc["chapter"] != current_chapter:
            current_chapter = doc["chapter"]
            lines.append(f"\\c {current_chapter}")
            lines.append("\\p")
        lines.append(f"\\v {doc['verse']} {text}")

    return lines


class ExportRequest(BaseModel):
    language_code: str
    output_dir: str


class ExportResponse(BaseModel):
    success: bool
    files_written: int
    message: str


@router.post("/export-usfm", response_model=ExportResponse)
async def export_usfm(request: ExportRequest):
    """
    Export all books for a language to USFM files in the specified directory.

    Request: { language_code: str, output_dir: str }
    Response: { success: bool, files_written: int, message: str }
    """
    try:
        # 1. Read the language row, its translated verses and its book names in one
        # transaction. The verses are skipped when the language will be rejected.
        def read(conn: sqlite3.Connection):
            row = conn.execute(
                "SELECT data FROM languages WHERE language_code = ?", (request.language_code,)
            ).fetchone()
            language_doc = json.loads(row[0]) if row else None
            if language_doc is None or language_doc.get("is_base_language"):
                return language_doc, [], {}
            verses = conn.execute(
                "SELECT book_code, chapter, verse, translated_text FROM bible_texts "
                "WHERE language_code = ? ORDER BY book_code, chapter, verse",
                (request.language_code,),
            ).fetchall()
            names = conn.execute(
                "SELECT book_code, json_extract(data, '$.book_name') FROM bible_books "
                "WHERE language_code = ?",
                (request.language_code,),
            ).fetchall()
            return (
                language_doc,
                verses,
                {book_code: name for book_code, name in names if name},
            )

        language_doc, verse_rows, book_names = await run_db(read)

        # 2. Validate language exists and is not a base language
        if not language_doc:
            raise HTTPException(
                status_code=400, detail=f"Language '{request.language_code}' not found"
            )
        if language_doc.get("is_base_language"):
            raise HTTPException(status_code=400, detail="Cannot export base language")

        lang_name = language_doc.get("language_name", request.language_code)

        # 3. Sanitize language_code for filename use (prevent path traversal)
        safe_lang = re.sub(r"[^a-z0-9_]", "_", request.language_code.lower())

        # 4. Validate output_dir
        real_path = await asyncio.to_thread(resolve_writable_dir, request.output_dir)

        # 5. Group the verses by book (they arrive in book, chapter, verse order)
        books: dict[str, list] = {}
        for book_code, chapter, verse, translated_text in verse_rows:
            books.setdefault(book_code, []).append(
                {"chapter": chapter, "verse": verse, "translated_text": translated_text}
            )

        # 6. Write one USFM file per book
        files_written = 0
        for book_code, verses in books.items():
            entry = _BOOK_EXPORT_MAP.get(book_code)
            if entry is None:
                logger.warning(f"Skipping {book_code}: not in _BOOK_EXPORT_MAP")
                continue

            usfm_code, display_name, order = entry
            book_name = book_names.get(book_code) or display_name

            lines = _build_usfm_content(book_code, verses, book_name, lang_name)

            # 6c. Skip books with no translated verses
            if not any(line.startswith("\\v ") for line in lines):
                logger.warning(f"Skipping {book_code}: no translated verses")
                continue

            filename = f"{order:03d}-{usfm_code}{safe_lang}.usfm"
            await asyncio.to_thread(
                Path(real_path, filename).write_text, "\n".join(lines), encoding="utf-8"
            )

            files_written += 1

        return ExportResponse(
            success=True,
            files_written=files_written,
            message=f"Exported {files_written} book(s) to {real_path}",
        )

    except HTTPException:
        raise
    except Exception as e:
        raise api_error(f"Export USFM for {request.language_code}", e) from e
