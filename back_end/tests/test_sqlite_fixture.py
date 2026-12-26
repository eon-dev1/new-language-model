# tests/test_sqlite_fixture.py
"""
Tests for the ``sqlite_db`` fixture: that it redirects ``run_db``'s default
database to a fresh file with the schema built.
"""

from pathlib import Path

from db_connector.sqlite_connection import run_db


async def test_path_less_run_db_uses_fixture_file_with_schema(sqlite_db):
    def inspect_database(conn):
        # database_list rows are (seq, name, file); row 0 is the "main" database.
        database_file = conn.execute("PRAGMA database_list").fetchone()[2]
        languages_row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'languages'"
        ).fetchone()
        # resolve(), not string equality: macOS /var vs /private/var, Windows path
        # forms. Done here so the blocking Path calls stay off the event loop.
        is_fixture_file = Path(database_file).resolve() == sqlite_db.resolve()
        return is_fixture_file, languages_row is not None

    is_fixture_file, languages_exists = await run_db(inspect_database)

    assert is_fixture_file
    assert languages_exists
