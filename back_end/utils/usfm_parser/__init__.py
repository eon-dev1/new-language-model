# back_end/utils/usfm_parser/__init__.py
"""
USFM Parser Module

A reusable module for parsing USFM (Unified Standard Format Markers) Bible files
and importing them into SQLite.

Usage:
    # Parse a single file
    from utils.usfm_parser import parse_usfm_file, ParsedVerse
    result = parse_usfm_file("path/to/bible.usfm")
    for verse in result.verses:
        print(f"{verse.book_name} {verse.chapter}:{verse.verse} - {verse.clean_text}")

    # Parse a directory
    from utils.usfm_parser import parse_usfm_directory
    result = parse_usfm_directory("path/to/usfm/directory/")

    # Import into the database
    import asyncio
    from utils.usfm_parser import import_usfm_directory
    result = asyncio.run(import_usfm_directory(
        "path/to/usfm/directory/",
        language_code="english",
    ))

Components:
    - remove_usfm_markers: Clean USFM markers from text (keeps content)
    - usfm_book_codes: USFM code to stored book_code mapping
    - usfm_parser: Core parsing logic for extracting verses
    - usfm_importer: SQLite import with upsert
"""

# Core text cleaning
from .remove_usfm_markers import remove_usfm_markers

# Book code mapping
from .usfm_book_codes import (
    BOOK_CODE_TO_USFM,
    USFM_TO_BOOK_CODE,
    USFM_TO_BOOK_NAME,
    book_code_to_usfm_code,
    book_name_to_book_code,
    get_all_book_codes,
    get_all_usfm_codes,
    is_valid_usfm_code,
    usfm_code_to_book_code,
    usfm_code_to_book_name,
)

# Importer
from .usfm_importer import (
    ImportResult,
    import_usfm_directory,
    import_usfm_file,
)

# Parser
from .usfm_parser import (
    ParsedVerse,
    ParseResult,
    iter_usfm_verses,
    parse_usfm_directory,
    parse_usfm_file,
)

__all__ = [
    # Book code mapping
    "BOOK_CODE_TO_USFM",
    "USFM_TO_BOOK_CODE",
    "USFM_TO_BOOK_NAME",
    # Result types
    "ImportResult",
    "ParseResult",
    "ParsedVerse",
    # Functions (book codes, parser, importer, text cleaning)
    "book_code_to_usfm_code",
    "book_name_to_book_code",
    "get_all_book_codes",
    "get_all_usfm_codes",
    "import_usfm_directory",
    "import_usfm_file",
    "is_valid_usfm_code",
    "iter_usfm_verses",
    "parse_usfm_directory",
    "parse_usfm_file",
    "remove_usfm_markers",
    "usfm_code_to_book_code",
    "usfm_code_to_book_name",
]
