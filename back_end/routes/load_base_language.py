# load_base_language.py
"""
Endpoint to ensure the base language (English WEB) is loaded into the database.

Idempotent: returns immediately if already loaded, otherwise runs the full
USFM import from bundled data. Designed for future extensibility — additional
base languages (Hebrew, Greek) slot in by adding constants and a branch.
"""

import json
import logging
import uuid
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from db_connector.sqlite_connection import run_db
from shared.storage_conventions import utc_now_iso
from utils.phrase_index.builder import build_phrase_index
from utils.usfm_parser.usfm_importer import (
    import_usfm_directory,
    sync_bible_books_from_texts,
)
from utils.word_index.builder import build_word_index

from .dependencies import api_error

logger = logging.getLogger(__name__)
router = APIRouter()

# ── English constants ──────────────────────────────────────────────────────────

ENGLISH_LANGUAGE_CODE = "english"
ENGLISH_LANGUAGE_NAME = "English"

# routes/ → back_end/ → [project_root] → data/bibles/eng-web_usfm/
BUNDLED_ENGLISH_USFM = Path(__file__).parent.parent.parent / "data" / "bibles" / "eng-web_usfm"

SUPPORTED_BASE_LANGUAGES = {ENGLISH_LANGUAGE_CODE}

# ── Pydantic models ────────────────────────────────────────────────────────────


class EnsureBaseLanguageRequest(BaseModel):
    language_code: str = "english"


class EnsureBaseLanguageResponse(BaseModel):
    success: bool
    already_loaded: bool
    language_code: str
    message: str
    verses_imported: int = 0
    verses_updated: int = 0
    books_processed: int = 0
    warnings: list[str] = []


# ── Endpoint ───────────────────────────────────────────────────────────────────


@router.post("/ensure-base-language", response_model=EnsureBaseLanguageResponse)
async def ensure_base_language(request: EnsureBaseLanguageRequest):
    """
    Ensure the selected base language is loaded in the database.

    Idempotent — returns immediately if already loaded (fast path).
    On first run, imports ~31k verses from bundled USFM data (~30s).
    """
    if request.language_code not in SUPPORTED_BASE_LANGUAGES:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Unsupported base language: '{request.language_code}'. "
                f"Currently supported: {sorted(SUPPORTED_BASE_LANGUAGES)}"
            ),
        )

    # ── Fast path: already fully loaded ───────────────────────────────────────
    # json_extract returns 1 for a stored true, so compare with 1.
    existing = await run_db(
        lambda conn: conn.execute(
            "SELECT 1 FROM languages WHERE language_code = ? "
            "AND json_extract(data, '$.base_language_load_complete') = 1",
            (ENGLISH_LANGUAGE_CODE,),
        ).fetchone()
    )
    if existing:
        logger.info("English base language already loaded — returning fast path")
        return EnsureBaseLanguageResponse(
            success=True,
            already_loaded=True,
            language_code=ENGLISH_LANGUAGE_CODE,
            message="English base language already loaded",
            verses_imported=0,
            verses_updated=0,
            books_processed=0,
            warnings=[],
        )

    # ── Validate bundled USFM path ─────────────────────────────────────────────
    if not BUNDLED_ENGLISH_USFM.exists():
        raise HTTPException(
            status_code=500,
            detail=f"Bundled English USFM data not found at: {BUNDLED_ENGLISH_USFM}",
        )

    logger.info(f"Starting English base language import from {BUNDLED_ENGLISH_USFM}")

    try:
        result = await import_usfm_directory(
            dirpath=BUNDLED_ENGLISH_USFM,
            language_code=ENGLISH_LANGUAGE_CODE,
            language_name=ENGLISH_LANGUAGE_NAME,
        )

        if result.errors:
            logger.warning(f"English import completed with errors: {result.errors}")

        total_verses = result.verses_imported + result.verses_updated

        # ── Upsert languages document ──────────────────────────────────────────
        # The load flag is true only when no file failed to write. Parse
        # rejections do not count: the bundled directory has front matter and
        # deuterocanon files the parser rejects on every healthy load.
        # The seeded row keeps its id, created_at, status and metadata.source
        # (the insert document is used only when there is no row), so this is an
        # upsert that sets named keys, never INSERT OR REPLACE. Booleans and
        # objects go in through json(?): a bound Python bool would be stored as 1,
        # and translation_stats is replaced whole, which json_patch would not do.
        now = utc_now_iso()
        load_complete = not result.failed_files

        def save_language(conn) -> None:
            verses_verified = conn.execute(
                "SELECT COUNT(*) FROM bible_texts WHERE language_code = ? AND human_verified = 1",
                (ENGLISH_LANGUAGE_CODE,),
            ).fetchone()[0]
            translation_stats = {
                "books_started": result.books_processed,
                "books_completed": 0,
                "verses_translated": total_verses,
                "verses_verified": verses_verified,
                "last_updated": now,
            }
            language_doc = {
                "language_name": ENGLISH_LANGUAGE_NAME,
                "language_code": ENGLISH_LANGUAGE_CODE,
                "is_base_language": True,
                "base_language_load_complete": load_complete,
                "total_verses": total_verses,
                "translation_stats": translation_stats,
                "metadata": {"creator": "bundled_import"},
                "created_at": now,
                "status": "active",
            }
            conn.execute(
                "INSERT INTO languages (id, data) VALUES (?, ?) "
                "ON CONFLICT (language_code) DO UPDATE SET data = json_set(data, "
                "'$.language_name', json(?), "
                "'$.is_base_language', json(?), "
                "'$.base_language_load_complete', json(?), "
                "'$.total_verses', json(?), "
                "'$.translation_stats', json(?), "
                "'$.metadata.creator', json(?))",
                (
                    str(uuid.uuid4()),
                    json.dumps(language_doc),
                    json.dumps(ENGLISH_LANGUAGE_NAME),
                    json.dumps(True),
                    json.dumps(load_complete),
                    json.dumps(total_verses),
                    json.dumps(translation_stats),
                    json.dumps("bundled_import"),
                ),
            )

        await run_db(save_language, write=True)
        logger.info(f"English language document upserted ({total_verses} total verses)")

        # ── Non-fatal post-import steps ────────────────────────────────────────
        warnings = []

        try:
            idx = await build_word_index(ENGLISH_LANGUAGE_CODE)
            logger.info(f"Word index built: {idx['words_indexed']} words in {idx['duration_ms']}ms")
        except Exception as e:
            warnings.append("Word index build failed")
            logger.warning(f"Word index build failed (non-fatal): {e}")

        try:
            pidx = await build_phrase_index(ENGLISH_LANGUAGE_CODE)
            logger.info(
                f"Phrase index built: {pidx['phrases_emitted']} phrases in {pidx['duration_ms']}ms"
            )
        except Exception as e:
            warnings.append("Phrase index build failed")
            logger.warning(f"Phrase index build failed (non-fatal): {e}")

        try:
            synced = await sync_bible_books_from_texts(ENGLISH_LANGUAGE_CODE)
            logger.info(f"bible_books sync: {synced} books")
        except Exception as e:
            warnings.append("Bible books sync failed")
            logger.warning(f"Bible books sync failed (non-fatal): {e}")

        if result.failed_files:
            warnings.append("Some books failed to import")

        message = (
            f"Imported {result.verses_imported} verses, "
            f"updated {result.verses_updated} existing verses "
            f"across {result.books_processed} books"
        )

        return EnsureBaseLanguageResponse(
            success=True,
            already_loaded=False,
            language_code=ENGLISH_LANGUAGE_CODE,
            message=message,
            verses_imported=result.verses_imported,
            verses_updated=result.verses_updated,
            books_processed=result.books_processed,
            warnings=warnings,
        )

    except HTTPException:
        raise
    except Exception as e:
        raise api_error("Ensure base language (English)", e) from e
