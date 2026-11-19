# db_backup.py
"""
Database backup endpoint.

Uses mongodump to create a gzipped BSON backup of the live MongoDB database,
restorable with mongorestore --gzip.
"""

import asyncio
import logging
import shutil
import stat
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from db_connector.settings import MongoDBSettings

from .dependencies import api_error, get_db_settings, resolve_writable_dir

logger = logging.getLogger(__name__)
router = APIRouter()


def _find_mongodump() -> str | None:
    """Return the path of the bundled mongodump binary, or None if it isn't installed.

    Blocking filesystem calls: run with `await asyncio.to_thread(...)`.
    """
    ext = ".exe" if sys.platform == "win32" else ""
    path = Path.home() / ".nlm" / "bin" / f"mongodump{ext}"
    return str(path) if path.is_file() else None


class BackupRequest(BaseModel):
    output_dir: str


class BackupResponse(BaseModel):
    success: bool
    backup_dir: str
    message: str
    duration_ms: float


@router.post("/backup-database", response_model=BackupResponse)
async def backup_database(
    request: BackupRequest, settings: MongoDBSettings = Depends(get_db_settings)
):
    """
    Backup the live MongoDB database using mongodump.

    Creates a timestamped subdirectory with gzipped BSON files, restorable
    with `mongorestore --gzip --dir <backup_dir>`.

    Request: { output_dir: str }
    Response: { success: bool, backup_dir: str, message: str, duration_ms: float }
    """
    start_time = datetime.now(UTC)

    try:
        # 1. Validate output_dir
        real_path = await asyncio.to_thread(resolve_writable_dir, request.output_dir)

        # 2. Resolve mongodump binary path
        mongodump_path = await asyncio.to_thread(_find_mongodump)
        if mongodump_path is None:
            raise HTTPException(
                status_code=500,
                detail="mongodump binary not found. Run 'npm run prepare:mongo' in front_end/ to download MongoDB tools.",
            )

        # 3. Create timestamped subdirectory name
        timestamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
        backup_subdir = str(Path(real_path, f"nlm_backup_{timestamp}"))

        # 4. Write connection URI to temp config file (keeps credentials off process listing)
        uri_cfg = f'uri: "{settings.mongodb_connection_string}"\n'
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".yaml", delete=False, prefix="nlm_backup_"
        ) as cfg_fd:
            cfg_fd.write(uri_cfg)
        cfg_path = Path(cfg_fd.name)

        # Everything from here on, including the chmod, must be inside this try: the file
        # holds the connection URI, and any await before the try would let a cancelled
        # request (or a failing chmod) skip the cleanup in `finally`.
        try:
            if sys.platform != "win32":
                await asyncio.to_thread(cfg_path.chmod, stat.S_IRUSR)  # owner-read only (0o400)

            # 5. Build mongodump command
            cmd = [
                mongodump_path,
                f"--config={cfg_path}",
                f"--db={settings.database_name}",
                "--gzip",
                f"--out={backup_subdir}",
            ]

            logger.info(f"Starting backup to {backup_subdir}")

            # 6. Run mongodump with timeout
            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
                )

                try:
                    _stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=600)
                except TimeoutError as e:
                    # Kill the process on timeout
                    logger.error(f"Backup timeout (600s) for {backup_subdir}")
                    proc.kill()
                    await proc.wait()
                    # Clean up partial backup
                    shutil.rmtree(backup_subdir, ignore_errors=True)
                    raise HTTPException(
                        status_code=500, detail="Backup timed out after 600 seconds"
                    ) from e

            except asyncio.CancelledError as e:
                # Process was cancelled
                proc.kill()
                await proc.wait()
                shutil.rmtree(backup_subdir, ignore_errors=True)
                raise HTTPException(status_code=500, detail="Backup operation was cancelled") from e

        finally:
            # Always clean up the temp config file. The worker thread starts as soon as
            # to_thread is called, so the unlink still runs if this task is cancelled again.
            await asyncio.to_thread(cfg_path.unlink)

        # 6. Check return code
        if proc.returncode != 0:
            # mongodump failed — clean up partial backup
            stderr_text = stderr.decode("utf-8", errors="replace") if stderr else ""
            shutil.rmtree(backup_subdir, ignore_errors=True)
            logger.error(f"mongodump failed with code {proc.returncode}: {stderr_text}")
            raise HTTPException(status_code=500, detail="Backup failed")

        # 7. Success
        duration_ms = (datetime.now(UTC) - start_time).total_seconds() * 1000
        message = f"Backup completed successfully to {backup_subdir}"
        logger.info(f"{message} (duration: {duration_ms:.0f}ms)")

        return BackupResponse(
            success=True, backup_dir=backup_subdir, message=message, duration_ms=duration_ms
        )

    except HTTPException:
        raise
    except Exception as e:
        raise api_error("Backup", e) from e
