# languages.py
"""
Languages endpoint for listing all available languages in the translation system.

Always auto-detects languages from the verse rows in ``bible_texts`` to find all
language projects. Returns list of languages with their metadata and translation
progress.
"""

import json
import logging
from typing import Any

from fastapi import APIRouter

from db_connector.sqlite_connection import run_db
from utils.usfm_parser.usfm_book_codes import OT_BOOK_CODES

from .dependencies import api_error

router = APIRouter()
logger = logging.getLogger(__name__)

# One pass over the verse rows. The display name comes from the languages row,
# not from the verse rows: those carry whatever name each import was given, and
# the same language can hold different spellings across its rows.
# ``:ot`` is the JSON array of Old Testament book codes; every other stored book
# code counts as New Testament.
_LANGUAGE_TOTALS_SQL = """
SELECT t.language_code,
       (SELECT json_extract(l.data, '$.language_name')
          FROM languages l WHERE l.language_code = t.language_code),
       COUNT(*),
       SUM(t.human_verified = 1),
       SUM(t.book_code IN (SELECT value FROM json_each(:ot))),
       SUM(t.book_code IN (SELECT value FROM json_each(:ot)) AND t.human_verified = 1)
  FROM bible_texts t
 GROUP BY t.language_code
"""


@router.get("/languages", response_model=dict[str, Any])
async def get_languages() -> dict[str, Any]:
    """
    Get all languages in the translation system.

    Always checks the verse rows for language projects to ensure newly
    imported projects are detected automatically.

    Returns:
        dict: Contains:
            - languages (list): List of language objects with:
                - language_name (str): Display name (the language's stored name,
                  or its code when the name is missing or empty)
                - language_code (str): Normalized code
                - is_base_language (bool): Whether this is English (base)
                - status (str): active/inactive
                - total_verses (int): Number of verses
                - verified_count (int): Number of human-verified verses
                - verification_progress (dict): Percentage breakdown with:
                    - old_testament (float): OT verification % (0-100)
                    - new_testament (float): NT verification % (0-100)
                    - total (float): Overall verification % (0-100)
            - count (int): Total number of languages

    Raises:
        HTTPException: 500 if database query fails
    """
    try:
        totals = await run_db(
            lambda conn: conn.execute(
                _LANGUAGE_TOTALS_SQL, {"ot": json.dumps(OT_BOOK_CODES)}
            ).fetchall()
        )

        languages = []
        for code, stored_name, total, verified, ot_total, ot_verified in totals:
            nt_total = total - ot_total
            nt_verified = verified - ot_verified
            languages.append(
                {
                    "language_code": code,
                    # An empty name counts as missing.
                    "language_name": stored_name or code,
                    "total_verses": total,
                    "verified_count": verified,
                    "verification_progress": {
                        "old_testament": (ot_verified / max(ot_total, 1)) * 100,
                        "new_testament": (nt_verified / max(nt_total, 1)) * 100,
                        "total": (verified / max(total, 1)) * 100,
                    },
                    "status": "active",
                    "is_base_language": code == "english",
                }
            )
        languages.sort(key=lambda language: language["language_name"])

        logger.info(f"Detected {len(languages)} languages from bible_texts")

        return {"languages": languages, "count": len(languages)}

    except Exception as e:
        raise api_error("Retrieve languages", e) from e
