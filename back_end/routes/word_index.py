"""
Word index management endpoints.

POST /word-index/rebuild  - Rebuild word index for a specific language
"""

import logging

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from db_connector.sqlite_connection import run_db
from utils.word_index.builder import build_word_index

from .dependencies import api_error

logger = logging.getLogger(__name__)
router = APIRouter()


class RebuildRequest(BaseModel):
    language_code: str


@router.post("/word-index/rebuild")
async def rebuild_word_index(request: RebuildRequest):
    """Rebuild word index for a specific language. Troubleshooting escape hatch."""
    # 404 is decided on the row, not on the extracted value: json_extract
    # returns NULL both for a missing row and for a row without the key.
    row = await run_db(
        lambda conn: conn.execute(
            "SELECT json_extract(data, '$.is_base_language') FROM languages "
            "WHERE language_code = ?",
            (request.language_code,),
        ).fetchone()
    )

    if row is None:
        raise HTTPException(status_code=404, detail=f"Language '{request.language_code}' not found")

    if row[0]:
        raise HTTPException(
            status_code=400, detail="Cannot rebuild index for base language (English)"
        )

    try:
        result = await build_word_index(request.language_code)
        logger.info(
            f"Word index rebuilt for {request.language_code}: {result['words_indexed']} words"
        )
        return {"success": True, "language_code": request.language_code, **result}
    except Exception as e:
        raise api_error(f"Word index rebuild for {request.language_code}", e) from e
