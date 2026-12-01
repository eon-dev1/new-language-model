# tests/test_sqlite_fixture.py
"""
Tests for the ``sqlite_db`` fixture: that it redirects ``run_db``'s default
database to a fresh file with the schema built, and that Mongo is unreachable
while it is active.
"""

from pathlib import Path

import pytest

from db_connector import connection
from db_connector.connection import MongoDBConnector, get_mongodb_connector
from db_connector.sqlite_connection import run_db
from mcp_server import server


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


async def test_mongo_connect_is_refused(sqlite_db):
    with pytest.raises(AssertionError, match="Mongo"):
        await MongoDBConnector().connect()


@pytest.fixture
def leftover_connectors(monkeypatch):
    """Simulate connectors cached by earlier Mongo-backed tests."""
    leftover_connector = object()
    monkeypatch.setattr(connection, "_global_connector", leftover_connector)
    monkeypatch.setattr(server, "_db", leftover_connector)


# leftover_connectors must come first: pytest sets fixtures up in argument order,
# and sqlite_db has to find the caches already filled for the test to mean anything.
async def test_cached_connectors_cannot_bypass_refusal(leftover_connectors, sqlite_db):
    with pytest.raises(AssertionError, match="Mongo"):
        await get_mongodb_connector()
    with pytest.raises(AssertionError, match="Mongo"):
        await server.get_db()
    assert connection._global_connector is None
    assert server._db is None
