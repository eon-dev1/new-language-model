"""
Phrase index builder.

Builds or rebuilds the ``phrase_index`` rows for a language from its
``bible_texts`` rows: every verse is tokenized, 4-grams are generated, and
each recurring 4-gram (df >= 2) gets one row.

The stored phrase form is canonical:
    phrase = " ".join(tokenize_verse(text))
Builder and MCP tool (get_phrase_context) MUST construct lookup keys with
the same form. A mismatch is the most plausible silent-failure mode.

For non-base (target) languages, only verses with human_verified = 1
contribute — this is what protects the consistency signal.

Usage as CLI:
    python -m utils.phrase_index.builder --language bughotu

Safe to run while the backend is active: the rebuild replaces a language's
rows in one transaction. A rebuild that overlaps another one (the in-app
scheduler, or a second CLI run) may leave the older result until the next
rebuild, because each reads in one transaction and writes in another.
"""

import json
import logging
import sqlite3
import time
from pathlib import Path
from typing import Any

from db_connector.sqlite_connection import run_db
from shared.storage_conventions import utc_now_iso
from utils.word_index.builder import is_base_language
from utils.word_index.tokenizer import tokenize_verse

logger = logging.getLogger(__name__)

# 4-gram size — fixed. The tool only generates 4-grams from input text, so
# emitting anything with n != 4 would be unreachable from the query path.
N_PHRASE = 4

# Minimum df to emit. Non-recurring phrases are noise for a consistency signal.
PHRASE_MIN_DF = 2

# Cap on stored locations per phrase. Mirrors word_index MAX_OCCURRENCES.
# NOTE: this caps the stored list only. `df` is tracked via a separate counter
# and is NOT bounded by MAX_LOCATIONS — see the reconciliation block below.
MAX_LOCATIONS = 1000

# Verse order is alphabetical by book_code (1_chronicles, 1_corinthians, ...),
# not canonical book order, so the location sample starts there. Target
# languages count only human-verified verses.
_BASE_VERSES_SQL = (
    "SELECT book_code, chapter, verse, english_text FROM bible_texts "
    "WHERE language_code = ? ORDER BY book_code, chapter, verse"
)
_TARGET_VERSES_SQL = (
    "SELECT book_code, chapter, verse, translated_text FROM bible_texts "
    "WHERE language_code = ? AND human_verified = 1 ORDER BY book_code, chapter, verse"
)

_INSERT_SQL = (
    "INSERT INTO phrase_index (language_code, phrase, n, df, min_word_df, locations, "
    "last_rebuilt) VALUES (?, ?, ?, ?, ?, ?, ?)"
)


def _compute_rows(conn: sqlite3.Connection, language_code: str) -> tuple[list[tuple], int]:
    """
    Read the language's verses and return its index rows, ready to insert.

    1. Filter verses:
       - base language (English): all verses
       - target languages: human_verified = 1 only
    2. Read in book_code, chapter, verse order
    3. Tokenize each verse, generate 4-grams
    4. Track distinct verse-df per token (for min_word_df)
    5. Track df + locations per 4-gram, deduplicated by verse ref
    6. Emit one row per 4-gram with df >= PHRASE_MIN_DF

    Runs inside the read call so the work stays off the event loop and the
    write call holds the lock only for the delete and the inserts.
    """
    sql = _BASE_VERSES_SQL if is_base_language(conn, language_code) else _TARGET_VERSES_SQL

    # Per-token df (distinct verses containing the token) — for min_word_df.
    # Tracked as set of verse-id keys during the pass, collapsed to counts
    # at the end to bound peak memory.
    word_df_sets: dict[str, set[tuple[str, int, int]]] = {}

    # Per-phrase state.
    # df: distinct verses containing this 4-gram (NOT bounded by MAX_LOCATIONS).
    # locations: capped sample of verse refs, in verse order.
    phrase_df: dict[str, int] = {}
    phrase_locations: dict[str, list[dict[str, Any]]] = {}

    verses_processed = 0

    for book_code, chapter, verse, text in conn.execute(sql, (language_code,)):
        if not text or not text.strip():
            continue

        verses_processed += 1
        tokens = tokenize_verse(text)
        verse_key = (book_code, chapter, verse)

        # Word-df tracking (distinct verses per token)
        for tok in tokens:
            s = word_df_sets.get(tok)
            if s is None:
                s = set()
                word_df_sets[tok] = s
            s.add(verse_key)

        # Verses with < N tokens produce no grams.
        # NO short-verse fallback: the tool only generates n=4 grams from input,
        # so any n<4 row the builder emitted would be unreachable from the query.
        if len(tokens) < N_PHRASE:
            continue

        # 4-grams within this verse — order matters for dedup ("first time seen
        # in this verse" test = "locations[-1] != verse_ref"). Intra-verse
        # repeats of the same 4-gram must count df once (a verse containing the
        # same formula twice is still one verse).
        for i in range(len(tokens) - N_PHRASE + 1):
            phrase = " ".join(tokens[i : i + N_PHRASE])

            locs = phrase_locations.get(phrase)
            if locs is None:
                locs = []
                phrase_locations[phrase] = locs
                phrase_df[phrase] = 0

            last = locs[-1] if locs else None
            new_verse = (
                last is None
                or last["book_code"] != book_code
                or last["chapter"] != chapter
                or last["verse"] != verse
            )
            if new_verse:
                # df counter is always incremented — NOT derived from
                # len(locations). Naive `df = len(locations)` under-counts by
                # (df - MAX_LOCATIONS) once past the cap.
                phrase_df[phrase] += 1
                if len(locs) < MAX_LOCATIONS:
                    locs.append(
                        {
                            "book_code": book_code,
                            "chapter": chapter,
                            "verse": verse,
                        }
                    )

    # Collapse word_df sets to counts (bound memory before row construction).
    word_df: dict[str, int] = {tok: len(s) for tok, s in word_df_sets.items()}
    word_df_sets.clear()

    # Emit one row per recurring 4-gram.
    now = utc_now_iso()
    rows: list[tuple] = []

    for phrase, df in phrase_df.items():
        if df < PHRASE_MIN_DF:
            continue

        tokens = phrase.split(" ")
        # min_word_df is the rarest token's word-df — the distinctiveness score
        # the tool filters on. Stored, not thresholded at build time.
        min_wdf = min(word_df.get(t, 0) for t in tokens)

        rows.append(
            (
                language_code,
                phrase,
                N_PHRASE,
                df,
                min_wdf,
                json.dumps(phrase_locations[phrase], ensure_ascii=False),
                now,
            )
        )

    return rows, verses_processed


async def build_phrase_index(language_code: str, db_path: Path | None = None) -> dict[str, Any]:
    """
    Full rebuild of phrase_index for a language.

    Reads and computes in one ``run_db`` call, then replaces the language's
    rows (delete, then insert) in one ``write=True`` call, so a failed insert
    leaves the previous index in place. An empty result is normal (a target
    language with no verified verses): the old rows are deleted and nothing
    is inserted.

    Args:
        language_code: Language to index (lowercased here)
        db_path: Database file; the default database when None

    Returns:
        {phrases_emitted: int, verses_processed: int, duration_ms: int}
    """
    start = time.monotonic()
    language_code = language_code.lower()

    rows, verses_processed = await run_db(lambda conn: _compute_rows(conn, language_code), db_path)

    def replace_rows(conn: sqlite3.Connection) -> None:
        conn.execute("DELETE FROM phrase_index WHERE language_code = ?", (language_code,))
        conn.executemany(_INSERT_SQL, rows)

    await run_db(replace_rows, db_path, write=True)

    duration_ms = int((time.monotonic() - start) * 1000)

    logger.info(
        f"phrase_index: {language_code} — "
        f"{len(rows)} phrases from {verses_processed} verses "
        f"in {duration_ms}ms"
    )

    return {
        "phrases_emitted": len(rows),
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

    # Add back_end to path for imports (mirrors word_index/builder.py)
    sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent.parent.parent))

    parser = argparse.ArgumentParser(
        description=(
            "Build phrase index for a language. Safe to run while the backend is "
            "active; a rebuild that overlaps another one may leave the older "
            "result until the next rebuild."
        )
    )
    parser.add_argument("--language", required=True, help="Language code (e.g., bughotu)")
    args = parser.parse_args()

    result = asyncio.run(build_phrase_index(args.language))
    print(
        f"Done: {result['phrases_emitted']} phrases from "
        f"{result['verses_processed']} verses in {result['duration_ms']}ms"
    )
