"""
Language tools for MCP server.

Tools:
- list_languages: Get all languages with progress stats
- get_language_info: Detailed info for one language
"""

import json
import sqlite3
from typing import Any

from db_connector.sqlite_connection import run_db
from mcp_server.tools.base import (
    ToolError,
    error_response,
    success_response,
    validate_language,
)


async def list_languages() -> dict[str, Any]:
    """
    Get all languages with progress stats.

    Returns:
        {
            "languages": [{code, name, status, is_base_language, translation_stats}],
            "count": int
        }
    """

    def read(conn: sqlite3.Connection) -> list[str]:
        rows = conn.execute("SELECT data FROM languages ORDER BY language_code").fetchall()
        return [row[0] for row in rows]

    docs = [json.loads(data) for data in await run_db(read)]

    languages = [
        {
            "code": doc["language_code"],
            "name": doc["language_name"],
            "status": doc.get("status", "active"),
            "is_base_language": doc.get("is_base_language", False),
            "translation_stats": doc.get("translation_stats", {}),
        }
        for doc in docs
    ]

    return success_response({"languages": languages, "count": len(languages)})


async def get_language_info(language_code: str) -> dict[str, Any]:
    """
    Get detailed info for one language.

    Args:
        language_code: The language code to look up

    Returns:
        Full language document or error response
    """
    try:
        return await validate_language(language_code)
    except ToolError as e:
        return error_response(e)
