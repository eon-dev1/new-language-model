# routes/dependencies.py
"""
FastAPI dependency injection and utilities for routes.

Provides error handling and path utilities.
"""

import logging
import os
from pathlib import Path

from fastapi import HTTPException

logger = logging.getLogger(__name__)


def api_error(operation: str, e: Exception, status: int = 500) -> HTTPException:
    """
    Create a standardized API error response.

    Logs the full exception details server-side while returning
    a clean error message to the client.

    Args:
        operation: Description of the failed operation (e.g., "retrieve languages")
        e: The exception that occurred
        status: HTTP status code (default 500)

    Returns:
        HTTPException ready to be raised
    """
    # exc_info=e, not logger.exception(): the exception is a parameter here, not
    # ambient. logger.exception() reads sys.exc_info(), which is only populated
    # inside an except block — a caller outside one would silently log
    # "NoneType: None" and lose the traceback.
    logger.error(f"{operation} failed", exc_info=e)
    return HTTPException(status_code=status, detail=f"{operation} failed")


def resolve_writable_dir(output_dir: str) -> str:
    """
    Return the real (symlink-resolved) path of a user-supplied output directory.

    Raises HTTPException 400 if it is not an existing, writable directory.
    These are blocking filesystem calls: from async handlers, run this with
    `await asyncio.to_thread(resolve_writable_dir, ...)`.
    """
    real_path = Path(output_dir).resolve()
    if not real_path.is_dir():
        raise HTTPException(
            status_code=400, detail="output_dir does not exist or is not a directory"
        )
    # No pathlib equivalent: os.access asks the OS whether this process can write here.
    if not os.access(real_path, os.W_OK):
        raise HTTPException(status_code=400, detail="output_dir is not writable")
    return str(real_path)
