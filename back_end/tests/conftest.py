# tests/conftest.py
"""Pytest configuration for USFM parser tests."""

import copy
import json
import sqlite3
import sys
import uuid
from pathlib import Path

import pytest
import pytest_asyncio

# Add the back_end directory to Python path for imports
# This allows imports like `from utils.usfm_parser import ...`
backend_dir = Path(__file__).parent.parent
if str(backend_dir) not in sys.path:
    sys.path.insert(0, str(backend_dir))

from db_connector import sqlite_connection
from db_connector.sqlite_connection import run_db
from db_connector.sqlite_schema import init_schema
from shared.logging_setup import install_logging
from shared.storage_conventions import to_utc_iso
from tests.helpers import as_utc

install_logging()


@pytest_asyncio.fixture
async def sqlite_db(tmp_path, monkeypatch):
    """
    Give the test a fresh SQLite file with the schema built, and return its Path.

    For tests of code that calls ``run_db`` without a ``db_path``: the default
    database location is redirected to the returned file, so that code never
    touches ``~/.nlm/data/``. ``sqlite_connection._default_db_path`` is patched
    rather than ``Path.home``, so nothing else that is resolved from the home
    directory changes.

    The file is built with ``init_schema`` only, so tables are empty (no English
    row); a test that needs it calls ``run_db(seed_required_data, write=True)``.
    """
    db_path = tmp_path / ".nlm" / "data" / "nlm.sqlite3"
    monkeypatch.setattr(sqlite_connection, "_default_db_path", lambda: db_path)
    # Safety interlock: if the redirect stops working (e.g. the function is
    # renamed or looked up differently), fail here, before anything can create
    # or open a database in the real home directory.
    assert sqlite_connection._default_db_path() == db_path

    # Explicit path, so building the schema never depends on the redirect.
    await run_db(init_schema, db_path, write=True)
    return db_path


@pytest.fixture(autouse=True)
def default_db_guard(tmp_path, monkeypatch):
    """
    Keep every test away from the real ``~/.nlm/data/nlm.sqlite3``.

    ``run_db`` with no path opens whatever ``_default_db_path`` returns, which is
    the developer's real database unless a test redirects it. This redirects it
    to a per-test temp file for every test (the ``tmp_path/.nlm/data/`` layout,
    so the directory ``chmod`` calls stay inside ``tmp_path``). A test that
    forgets to build its own database then fails with ``no such table`` instead
    of reading or writing real data. ``sqlite_db`` and any other fixture that
    redirects the path run later and take over.

    A test that must see the real function overrides this fixture by name with
    a no-op (``tests/unit/db_connector/`` does, because it tests the default
    path itself).
    """
    monkeypatch.setattr(
        sqlite_connection,
        "_default_db_path",
        lambda: tmp_path / ".nlm" / "data" / "nlm.sqlite3",
    )


# === Grammar document store (test seeding and read-back) ===
#
# Test bodies seed and read grammar documents through this one fixture, so they
# do not name a database. Documents cross the fixture boundary in a portable
# form: the two timestamp fields (`created_at`, `categories.*.updated_at`) are
# ISO strings on the way in (`seed`) and aware UTC datetimes on the way out
# (`read`). Only those named fields are converted, never every string that
# parses as a date, because note text can contain dates.


def _convert_grammar_timestamps(document: dict, convert) -> dict:
    """Return a copy of a grammar document with its two timestamp fields converted."""
    converted = copy.deepcopy(document)
    if converted.get("created_at") is not None:
        converted["created_at"] = convert(converted["created_at"])
    for category in converted.get("categories", {}).values():
        if isinstance(category, dict) and category.get("updated_at") is not None:
            category["updated_at"] = convert(category["updated_at"])
    return converted


class SqliteGrammarStore:
    """Seeds and reads `grammar_systems` documents in the test's SQLite file."""

    async def seed(self, language_code: str, document: dict) -> None:
        """Replace the language's grammar document with ``document``."""
        stored = _convert_grammar_timestamps(document, lambda value: to_utc_iso(as_utc(value)))
        stored["language_code"] = language_code

        def write(conn: sqlite3.Connection) -> None:
            conn.execute(
                "INSERT INTO grammar_systems (id, data) VALUES (?, ?) "
                "ON CONFLICT(language_code) DO UPDATE SET data = excluded.data",
                (str(uuid.uuid4()), json.dumps(stored)),
            )

        await run_db(write, write=True)

    async def read(self, language_code: str) -> dict | None:
        """Return the stored document, or None when there is none."""

        def read_row(conn: sqlite3.Connection) -> str | None:
            row = conn.execute(
                "SELECT data FROM grammar_systems WHERE language_code = ?", (language_code,)
            ).fetchone()
            return None if row is None else row[0]

        data = await run_db(read_row)
        if data is None:
            return None
        return _convert_grammar_timestamps(json.loads(data), as_utc)


@pytest.fixture
def grammar_store(sqlite_db):
    """Seed and read grammar documents; the database is gone with the test."""
    return SqliteGrammarStore()
