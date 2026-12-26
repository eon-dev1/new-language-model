"""
Tests for the FastAPI lifespan in main.py, which creates the SQLite schema and
seeds the required rows before the server binds. A failure there is fatal.

An autouse fixture redirects run_db's default path to a tmp_path file, so these
tests never touch the real ~/.nlm/data/.

These tests call `main.lifespan(main.app)` directly rather than going through
httpx's ASGITransport, since ASGITransport does not trigger the ASGI lifespan
protocol without an explicit lifespan manager.
"""

import sqlite3
from unittest.mock import patch

import pytest

import main
from db_connector import sqlite_connection
from db_connector.sqlite_schema import REQUIRED_LANGUAGES


@pytest.fixture(autouse=True)
def isolated_sqlite(tmp_path, monkeypatch):
    # lifespan initializes the SQLite file at run_db's default path; redirect it
    # so no test here creates or opens the real ~/.nlm/data/nlm.sqlite3. The
    # .nlm/data layout matters: because this path equals the (patched) default,
    # run_db chmods the two directories above the file to 0700, and this keeps
    # both inside tmp_path. A plain patch rather than the sqlite_db fixture,
    # which pre-builds the schema and so would hide whether lifespan created it.
    db_path = tmp_path / ".nlm" / "data" / "nlm.sqlite3"
    monkeypatch.setattr(sqlite_connection, "_default_db_path", lambda: db_path)
    # Safety interlock: fail before anything can open the real file.
    assert sqlite_connection._default_db_path() == db_path
    return db_path


@pytest.mark.asyncio
async def test_database_initialized_on_startup(isolated_sqlite):
    async with main.lifespan(main.app):
        pass

    # Reading the languages table proves the schema exists; the codes prove
    # the required rows were seeded (init_schema alone leaves it empty).
    conn = sqlite3.connect(isolated_sqlite)
    try:
        codes = {row[0] for row in conn.execute("SELECT language_code FROM languages")}
    finally:
        conn.close()
    assert codes == {language["language_code"] for language in REQUIRED_LANGUAGES}


@pytest.mark.asyncio
async def test_database_init_failure_escapes_lifespan():
    def failing_initialize(conn):
        raise sqlite3.OperationalError("disk I/O error")

    with (
        patch.object(main, "initialize_database", new=failing_initialize),
        pytest.raises(sqlite3.OperationalError),
    ):
        async with main.lifespan(main.app):
            pass
