"""Tests for the database backup route, run against a real temporary SQLite file."""

import contextlib
import os
import sqlite3
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

from routes import db_backup


def _output_dir_request(tmp_path: Path) -> tuple[Path, db_backup.BackupRequest]:
    output_dir = tmp_path / "out"
    output_dir.mkdir()
    return output_dir, db_backup.BackupRequest(output_dir=str(output_dir))


def _names(directory: Path) -> list[str]:
    return sorted(path.name for path in directory.iterdir())


def _permission_bits(path: Path) -> int:
    return path.stat().st_mode & 0o777


def _query_read_only(database: Path, sql: str) -> list[tuple]:
    uri = f"{database.as_uri()}?mode=ro"
    with contextlib.closing(sqlite3.connect(uri, uri=True)) as conn:
        return conn.execute(sql).fetchall()


async def test_row_still_in_the_wal_is_backed_up(sqlite_db, tmp_path):
    _, request = _output_dir_request(tmp_path)
    with contextlib.closing(sqlite3.connect(sqlite_db)) as holder:
        # The query makes this connection a real user of the WAL. Without it the
        # writer's close checkpoints the row into the main file, and a raw file
        # copy would pass this test.
        holder.execute("SELECT count(*) FROM languages").fetchall()
        with contextlib.closing(sqlite3.connect(sqlite_db)) as writer:
            writer.execute("CREATE TABLE marker (value)")
            writer.execute("INSERT INTO marker VALUES (1)")
            writer.commit()

        response = await db_backup.backup_database(request)

    backup_file = Path(response.backup_dir) / "nlm.sqlite3"
    assert _query_read_only(backup_file, "SELECT value FROM marker") == [(1,)]


async def test_backup_is_one_private_self_contained_file(sqlite_db, tmp_path):
    _, request = _output_dir_request(tmp_path)
    # A permissive umask, so the permissions asserted below come from the code.
    previous_umask = os.umask(0)
    try:
        response = await db_backup.backup_database(request)
    finally:
        os.umask(previous_umask)

    backup_dir = Path(response.backup_dir)
    _query_read_only(backup_dir / "nlm.sqlite3", "SELECT count(*) FROM languages")
    # A file left in WAL mode would have gained -wal and -shm files from that read.
    assert _names(backup_dir) == ["nlm.sqlite3"]
    if sys.platform != "win32":
        assert _permission_bits(backup_dir / "nlm.sqlite3") == 0o600
        assert _permission_bits(backup_dir) == 0o700


async def test_failed_copy_leaves_nothing(sqlite_db, tmp_path, monkeypatch):
    output_dir, request = _output_dir_request(tmp_path)
    target_names = []

    def fail_partway(source, target):
        target_names.append(target.name)
        target.write_bytes(b"incomplete")
        raise sqlite3.OperationalError("SENTINEL")

    monkeypatch.setattr(db_backup, "_copy_database", fail_partway)

    with pytest.raises(HTTPException) as error:
        await db_backup.backup_database(request)

    # An unfinished copy must never carry the final name: a killed process skips
    # the cleanup.
    assert target_names[0].endswith(".partial")
    assert _names(output_dir) == []
    assert error.value.detail == "Backup failed"


async def test_missing_output_dir_is_400(sqlite_db, tmp_path):
    request = db_backup.BackupRequest(output_dir=str(tmp_path / "absent"))

    with pytest.raises(HTTPException) as error:
        await db_backup.backup_database(request)

    assert error.value.status_code == 400
