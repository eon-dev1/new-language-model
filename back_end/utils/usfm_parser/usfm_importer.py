# usfm_importer.py
"""
SQLite import functionality for USFM Bible data.

Imports parsed USFM verses into ``bible_texts`` with upsert support, and keeps
``bible_books`` in step with what was imported. Every file is one write
transaction, so a file that fails to write leaves nothing of itself behind.
"""

import asyncio
import json
import logging
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from db_connector.sqlite_connection import run_db
from shared.storage_conventions import utc_now_iso

from .usfm_parser import ParsedVerse, parse_usfm_file

logger = logging.getLogger(__name__)

# ``id`` and ``created_at`` appear only in VALUES, so a re-import keeps the
# stored row's identity and creation time. The text columns, the verified flag
# and the timestamp are rewritten on every import.
_UPSERT_VERSE_SQL = """
INSERT INTO bible_texts (id, language_code, book_code, chapter, verse, english_text,
  translated_text, human_verified, language_name, created_at, updated_at, footnotes)
VALUES (:id, :language_code, :book_code, :chapter, :verse, :english_text,
  :translated_text, :human_verified, :language_name, :created_at, :updated_at, :footnotes)
ON CONFLICT (language_code, book_code, chapter, verse) DO UPDATE SET
  english_text = excluded.english_text, translated_text = excluded.translated_text,
  human_verified = excluded.human_verified, language_name = excluded.language_name,
  updated_at = excluded.updated_at, footnotes = excluded.footnotes
"""

# A bible_books row is (id, document). A re-sync patches the stored document
# instead of replacing it: json_patch merges objects recursively and replaces
# arrays, so ``chapters`` is replaced whole, the metadata keys the sync owns are
# refreshed and any other metadata key survives. ``created_at`` is removed from
# the patch so the stored value stays.
_UPSERT_BOOK_SQL = """
INSERT INTO bible_books (id, data) VALUES (?, ?)
ON CONFLICT (language_code, book_code) DO UPDATE SET
  data = json_patch(data, json_remove(excluded.data, '$.created_at'))
"""


@dataclass
class ImportResult:
    """
    Result of an import operation.

    ``errors`` collects every problem, parse rejections and write failures
    alike. ``failed_files`` holds only the files whose database write failed,
    which are the ones worth retrying: a parse rejection fails the same way
    every time.
    """

    verses_imported: int = 0
    verses_updated: int = 0
    books_processed: int = 0
    errors: list[str] = field(default_factory=list)
    failed_files: list[str] = field(default_factory=list)

    @property
    def total_processed(self) -> int:
        return self.verses_imported + self.verses_updated

    @property
    def success(self) -> bool:
        return self.total_processed > 0


def _verse_to_row(
    verse: ParsedVerse,
    language_code: str,
    language_name: str | None = None,
    human_verified: bool = False,
    now: str | None = None,
) -> dict:
    """
    Convert a ParsedVerse to the named parameters of the upsert statement.

    Args:
        verse: Parsed verse data
        language_code: Language code (e.g., "english", "kope")
        language_name: Display name for the language (optional, defaults to language_code)
        human_verified: Stored on the row
        now: Stored timestamp for this import (defaults to the current time)

    Returns:
        Dictionary of column values. ``id`` and ``created_at`` are only used
        when the row is new.
    """
    now = now or utc_now_iso()

    # For English (base language), text goes to english_text
    # For other languages, it could go to translated_text
    is_english = language_code.lower() == "english"

    return {
        "id": str(uuid.uuid4()),
        "language_code": language_code,
        "language_name": language_name or language_code,
        "book_code": verse.book_code,
        "chapter": verse.chapter,
        "verse": verse.verse,
        "english_text": verse.clean_text if is_english else "",
        "translated_text": "" if is_english else verse.clean_text,
        # The default arguments are deliberate: non-ASCII is escaped to \uXXXX,
        # the form the database converter wrote, so identical text compares equal.
        "footnotes": json.dumps(verse.footnotes or []),
        "human_verified": human_verified,
        "created_at": now,
        "updated_at": now,
    }


async def import_usfm_file(
    filepath: Path | str,
    language_code: str = "english",
    language_name: str | None = None,
    human_verified: bool = False,
    db_path: Path | None = None,
) -> ImportResult:
    """
    Import a single USFM file into ``bible_texts``.

    Args:
        filepath: Path to USFM file
        language_code: Target language code (default: "english")
        language_name: Display name for the language (optional)
        human_verified: Stored on every imported verse
        db_path: Database file; the default database when None

    Returns:
        ImportResult with statistics. A parse rejection goes into ``errors``
        only. A failed database write goes into ``errors`` and ``failed_files``
        and leaves nothing of the file in the database.
    """
    filepath = Path(filepath)
    result = ImportResult()

    parse_result = parse_usfm_file(filepath)
    if not parse_result.verses:
        result.errors.extend(parse_result.errors)
        if not parse_result.errors:
            result.errors.append(f"No verses parsed from {filepath}")
        return result

    logger.info(f"Importing {len(parse_result.verses)} verses to bible_texts")

    try:
        now = utc_now_iso()
        rows = [
            _verse_to_row(
                verse, language_code, language_name, human_verified=human_verified, now=now
            )
            for verse in parse_result.verses
        ]

        def write(conn) -> int:
            # executemany cannot return RETURNING rows and, for an upsert, its
            # rowcount includes updated rows, so count the language's rows around it.
            count_sql = "SELECT COUNT(*) FROM bible_texts WHERE language_code = ?"
            before = conn.execute(count_sql, (language_code,)).fetchone()[0]
            conn.executemany(_UPSERT_VERSE_SQL, rows)
            return conn.execute(count_sql, (language_code,)).fetchone()[0] - before

        inserted = await run_db(write, db_path, write=True)
    except Exception as e:
        error_msg = f"Database import error: {e}"
        logger.error(error_msg)
        result.errors.append(error_msg)
        result.failed_files.append(str(filepath))
        return result

    result.books_processed = parse_result.books_parsed
    result.verses_imported = inserted
    # A verse repeated inside the file counts as updated: it was written over.
    result.verses_updated = len(rows) - inserted
    logger.info(
        f"Import complete: {result.verses_imported} inserted, {result.verses_updated} updated"
    )
    return result


async def import_usfm_directory(
    dirpath: Path | str,
    language_code: str = "english",
    language_name: str | None = None,
    pattern: str | None = None,
    human_verified: bool = False,
    db_path: Path | None = None,
) -> ImportResult:
    """
    Import all USFM files from a directory into ``bible_texts``.

    Each file is its own transaction; a file that fails does not stop the rest.

    Args:
        dirpath: Path to directory containing USFM files
        language_code: Target language code (default: "english")
        language_name: Display name for the language (optional)
        pattern: Glob pattern for USFM files. If None, auto-detects (*.usfm, *.SFM, etc.)
        human_verified: Stored on every imported verse
        db_path: Database file; the default database when None

    Returns:
        ImportResult with combined statistics
    """
    dirpath = Path(dirpath)
    result = ImportResult()

    if not dirpath.exists():
        result.errors.append(f"Directory not found: {dirpath}")
        return result

    # Auto-detect file extension if pattern not specified
    if pattern is None:
        for try_pattern in ["*.usfm", "*.SFM", "*.sfm", "*.USFM"]:
            usfm_files = list(dirpath.glob(try_pattern))
            if usfm_files:
                pattern = try_pattern
                logger.info(f"Auto-detected USFM pattern: {pattern}")
                break
        else:
            pattern = "*.usfm"  # Default fallback

    usfm_files = sorted(dirpath.glob(pattern))
    if not usfm_files:
        result.errors.append(f"No USFM files found in {dirpath}")
        return result

    logger.info(f"Found {len(usfm_files)} USFM files to import")

    for usfm_file in usfm_files:
        logger.info(f"Processing: {usfm_file.name}")

        file_result = await import_usfm_file(
            usfm_file,
            language_code=language_code,
            language_name=language_name,
            human_verified=human_verified,
            db_path=db_path,
        )

        result.verses_imported += file_result.verses_imported
        result.verses_updated += file_result.verses_updated
        result.books_processed += file_result.books_processed
        result.errors.extend(file_result.errors)
        result.failed_files.extend(file_result.failed_files)

    logger.info(
        f"Directory import complete: {result.books_processed} books, "
        f"{result.verses_imported} inserted, {result.verses_updated} updated"
    )
    return result


async def sync_bible_books_from_texts(language_code: str, db_path: Path | None = None) -> int:
    """
    Create or update bible_books entries from bible_texts data.

    Runs after a USFM or HTML import to ensure bible_books has correct
    total_chapters, total_verses, and metadata for every imported book.
    Safe to call multiple times: an existing row keeps its id, ``created_at``
    and any metadata key this function does not write.

    Raises on a database failure, as the callers (import routes) handle it as
    a warning.

    Args:
        language_code: Language whose books are rebuilt
        db_path: Database file; the default database when None

    Returns number of books upserted.
    """
    from utils.usfm_parser.usfm_book_codes import (
        BOOK_CODE_TO_USFM,
        USFM_BOOK_DATA,
        get_all_book_codes,
    )

    def sync(conn) -> int:
        canonical_order_list = get_all_book_codes()
        order_map = {code: i + 1 for i, code in enumerate(canonical_order_list)}

        chapter_rows = conn.execute(
            "SELECT book_code, chapter, COUNT(*) FROM bible_texts "
            "WHERE language_code = ? GROUP BY book_code, chapter ORDER BY book_code, chapter",
            (language_code,),
        ).fetchall()

        chapters_by_book: dict[str, list[dict]] = {}
        for book_code, chapter, verse_count in chapter_rows:
            chapters_by_book.setdefault(book_code, []).append(
                {"chapter": chapter, "verse_count": verse_count}
            )

        now = utc_now_iso()
        book_rows = []
        for book_code, chapters in chapters_by_book.items():
            usfm_code = BOOK_CODE_TO_USFM.get(book_code, "")
            usfm_entry = USFM_BOOK_DATA.get(usfm_code)
            canonical_pos = order_map.get(book_code, 999)
            document = {
                "language_code": language_code,
                "book_code": book_code,
                "book_name": usfm_entry[1] if usfm_entry else book_code,
                "total_chapters": len(chapters),
                "total_verses": sum(c["verse_count"] for c in chapters),
                "chapters": chapters,
                "translation_status": "imported",
                "created_at": now,
                "updated_at": now,
                "metadata": {
                    "testament": "old" if canonical_pos <= 39 else "new",
                    "canonical_order": canonical_pos,
                },
            }
            book_rows.append((str(uuid.uuid4()), json.dumps(document)))

        conn.executemany(_UPSERT_BOOK_SQL, book_rows)
        return len(book_rows)

    books_synced = await run_db(sync, db_path, write=True)
    logger.info(f"Synced {books_synced} bible_books entries for {language_code}")
    return books_synced


if __name__ == "__main__":
    import sys

    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

    async def main():
        if len(sys.argv) < 2:
            print("Usage: python usfm_importer.py <usfm_file_or_directory> [language_code]")
            print("\nExamples:")
            print("  python usfm_importer.py data/bibles/engnet_usfm/")
            print("  python usfm_importer.py 02-GENengnet.usfm english")
            sys.exit(1)

        path = Path(sys.argv[1])
        language_code = sys.argv[2] if len(sys.argv) > 2 else "english"

        print("Importing USFM data to the database")
        print(f"  Path: {path}")
        print(f"  Language: {language_code}")
        print("-" * 50)

        # One-shot CLI: nothing else shares the event loop, so the stat calls are harmless.
        if path.is_file():  # noqa: ASYNC240
            result = await import_usfm_file(
                path,
                language_code=language_code,
            )
        elif path.is_dir():  # noqa: ASYNC240
            result = await import_usfm_directory(
                path,
                language_code=language_code,
            )
        else:
            print(f"Path not found: {path}")
            sys.exit(1)

        print("\nImport Results:")
        print(f"  Books processed: {result.books_processed}")
        print(f"  Verses inserted: {result.verses_imported}")
        print(f"  Verses updated: {result.verses_updated}")
        print(f"  Total processed: {result.total_processed}")

        if result.errors:
            print(f"\nErrors ({len(result.errors)}):")
            for error in result.errors[:10]:
                print(f"  - {error}")

        return result.success

    success = asyncio.run(main())
    sys.exit(0 if success else 1)
