# db_backup.py
"""
Database backup endpoint.

Writes a copy of the live SQLite database to
``<output_dir>/nlm_backup_<stamp>/nlm.sqlite3`` with SQLite's online backup API,
so a backup can be taken while the app is in use.

To restore a backup, in this order:

- Quit the app, and stop every other process using the database: MCP clients
  such as Claude Desktop or Claude Code, and any backend started by hand.
- Delete ``~/.nlm/data/nlm.sqlite3-wal`` and ``~/.nlm/data/nlm.sqlite3-shm`` if
  they exist, so an old WAL is not replayed onto the restored file.
- Copy the backup over ``~/.nlm/data/nlm.sqlite3``.
"""

import asyncio
import contextlib
import functools
import logging
import os
import shutil
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from db_connector.sqlite_connection import run_db

from .dependencies import api_error, resolve_writable_dir

logger = logging.getLogger(__name__)
router = APIRouter()

BACKUP_FILE_NAME = "nlm.sqlite3"


def _copy_database(source: sqlite3.Connection, target: Path) -> None:
    """Copy the live database into ``target``, an existing empty file."""
    with contextlib.closing(sqlite3.connect(target)) as destination:
        # The copy inherits WAL mode. Exclusive locking lets us leave WAL without
        # shared memory, which network shares do not reliably provide.
        destination.execute("PRAGMA locking_mode = EXCLUSIVE")
        # The online backup API includes commits that are still in the -wal
        # file. A plain file copy would silently miss them.
        source.backup(destination)
        # Leave WAL so the backup is one file with no -wal/-shm beside it. SQLite
        # can report the old mode instead of raising, so check the answer.
        mode = destination.execute("PRAGMA journal_mode = DELETE").fetchone()[0]
        if mode != "delete":
            raise sqlite3.OperationalError(f"backup left in journal mode {mode!r}")


def _write_backup(source: sqlite3.Connection, backup_dir: Path) -> None:
    """Create ``backup_dir`` holding a complete copy of the database, or nothing."""
    backup_dir.mkdir(mode=0o700)  # outside the try: never remove a directory we didn't create
    try:
        # A killed process skips the cleanup below and leaves an incomplete file
        # that still opens, so the final name is used only for a finished copy.
        partial = backup_dir / f"{BACKUP_FILE_NAME}.partial"
        # Create it owner-only before SQLite opens it, so it is never readable
        # by others, not even briefly.
        os.close(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        _copy_database(source, partial)
        partial.replace(backup_dir / BACKUP_FILE_NAME)
    except BaseException:
        shutil.rmtree(backup_dir, ignore_errors=True)
        raise


class BackupRequest(BaseModel):
    output_dir: str


class BackupResponse(BaseModel):
    success: bool
    backup_dir: str
    message: str
    duration_ms: float


@router.post("/backup-database", response_model=BackupResponse)
async def backup_database(request: BackupRequest):
    """
    Back up the live database into a new timestamped subdirectory of ``output_dir``.

    The module docstring has the restore steps. There is no timeout: the copy runs
    in a worker thread, which cannot be killed, so a cancelled request still
    finishes its copy.

    Request: { output_dir: str }
    Response: { success: bool, backup_dir: str, message: str, duration_ms: float }
    """
    start_time = datetime.now(UTC)

    try:
        real_path = await asyncio.to_thread(resolve_writable_dir, request.output_dir)

        # Microseconds keep two backups started in the same second apart.
        timestamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S_%f")
        backup_dir = Path(real_path, f"nlm_backup_{timestamp}")

        logger.info(f"Starting backup to {backup_dir}")
        # Keep the default read mode: with write=True the source connection holds
        # a write transaction, and the backup waits on it forever.
        await run_db(functools.partial(_write_backup, backup_dir=backup_dir))

        duration_ms = (datetime.now(UTC) - start_time).total_seconds() * 1000
        message = f"Backup completed successfully to {backup_dir}"
        logger.info(f"{message} (duration: {duration_ms:.0f}ms)")

        return BackupResponse(
            success=True, backup_dir=str(backup_dir), message=message, duration_ms=duration_ms
        )

    except HTTPException:
        raise
    except Exception as e:
        raise api_error("Backup", e) from e
