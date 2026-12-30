# check_connection.py
"""
Health check endpoint for the SQLite database.

This is the readiness probe the Electron main process polls during startup; it
only reads the status code. The body reports whether the database answered.
"""

import logging
from typing import Any

from fastapi import APIRouter

from db_connector.sqlite_connection import run_db

from .dependencies import api_error

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get("/check-connection", response_model=dict[str, Any])
async def check_connection() -> dict[str, Any]:
    """
    Check that the SQLite database can be opened and answers a query.

    A trivial ``SELECT 1`` on purpose: the probe runs about once a second while the
    app starts, and an integrity check scans the whole file. The lifespan has
    already proved the file opens and its schema exists; this shows the process
    can still reach it.

    Returns:
        dict: ``{"status": "healthy", "connected": True}``

    Raises:
        HTTPException: 500 if the query fails
    """
    try:
        await run_db(lambda conn: conn.execute("SELECT 1").fetchone())
        return {"status": "healthy", "connected": True}

    except Exception as e:
        raise api_error("Connection check", e) from e
