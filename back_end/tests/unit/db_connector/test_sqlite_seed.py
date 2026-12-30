# tests/unit/db_connector/test_sqlite_seed.py
"""
Seed-row unit tests for ``seed_required_data`` / ``initialize_database``.

Every ``run_db`` call passes an explicit ``db_path`` under ``tmp_path`` so
nothing touches the real ``~/.nlm/data/``.
"""

import copy
import json
import sqlite3
import uuid
from datetime import datetime

import pytest

from db_connector import sqlite_schema
from db_connector.sqlite_connection import run_db
from db_connector.sqlite_schema import (
    REQUIRED_LANGUAGES,
    init_schema,
    initialize_database,
    seed_required_data,
)

# A template with no language_code: the generated column's NOT NULL must reject it.
MALFORMED_LANGUAGES = [{"language_name": "x"}]


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "seed.sqlite3"


def _language_rows(conn: sqlite3.Connection) -> list[tuple[str, str, dict]]:
    rows = conn.execute("SELECT id, language_code, data FROM languages").fetchall()
    return [(row_id, code, json.loads(data)) for row_id, code, data in rows]


def _english_is_base_language(conn: sqlite3.Connection) -> int:
    return conn.execute(
        "SELECT json_extract(data, '$.is_base_language') FROM languages "
        "WHERE language_code = 'english'"
    ).fetchone()[0]


class TestSeedOnEmptyDatabase:
    async def test_seeds_once_and_second_run_changes_nothing(self, db_path):
        await run_db(initialize_database, db_path=db_path, write=True)
        first = await run_db(_language_rows, db_path=db_path)

        assert len(first) == 1
        row_id, code, data = first[0]
        assert code == "english"
        assert await run_db(_english_is_base_language, db_path=db_path) == 1

        created_at = data["created_at"]
        assert created_at == data["translation_stats"]["last_updated"]
        # Fixed-width stored timestamp form: 26 chars of date/time + "+00:00".
        assert len(created_at) == 32
        assert created_at.endswith("+00:00")
        datetime.fromisoformat(created_at)

        await run_db(initialize_database, db_path=db_path, write=True)
        second = await run_db(_language_rows, db_path=db_path)
        assert len(second) == 1
        assert second[0][0] == row_id
        assert second[0][2]["created_at"] == created_at

    async def test_seeded_row_is_only_a_placeholder(self, db_path):
        """The import alone may mark English as loaded; the seed must not."""
        await run_db(initialize_database, db_path=db_path, write=True)
        [(_, _, data)] = await run_db(_language_rows, db_path=db_path)
        assert "base_language_load_complete" not in data


class TestExistingRowWins:
    async def test_existing_english_row_is_not_touched(self, db_path):
        real_id = str(uuid.uuid4())
        real_data = json.dumps({"language_code": "english", "marker": "real"})

        def _insert_real_row(conn):
            init_schema(conn)
            conn.execute(
                "INSERT INTO languages (id, data) VALUES (?, ?)",
                (real_id, real_data),
            )

        await run_db(_insert_real_row, db_path=db_path, write=True)
        await run_db(initialize_database, db_path=db_path, write=True)

        rows = await run_db(_language_rows, db_path=db_path)
        assert len(rows) == 1
        row_id, _, data = rows[0]
        assert row_id == real_id
        assert data == {"language_code": "english", "marker": "real"}


class TestTemplateNotMutated:
    async def test_seeding_leaves_template_unchanged(self, db_path):
        before = copy.deepcopy(REQUIRED_LANGUAGES)
        await run_db(initialize_database, db_path=db_path, write=True)
        assert before == REQUIRED_LANGUAGES


class TestMalformedSeed:
    async def test_missing_language_code_raises(self, db_path, monkeypatch):
        monkeypatch.setattr(sqlite_schema, "REQUIRED_LANGUAGES", MALFORMED_LANGUAGES)
        # Schema in its own transaction, so the failed seed's rollback
        # leaves the tables in place to count.
        await run_db(init_schema, db_path=db_path, write=True)

        with pytest.raises(
            sqlite3.IntegrityError, match=r"NOT NULL constraint failed: languages\.language_code"
        ):
            await run_db(seed_required_data, db_path=db_path, write=True)

        count = await run_db(
            lambda conn: conn.execute("SELECT count(*) FROM languages").fetchone()[0],
            db_path=db_path,
        )
        assert count == 0

    async def test_failed_first_boot_leaves_no_tables(self, db_path, monkeypatch):
        """One transaction: a failed seed also rolls back the DDL."""
        monkeypatch.setattr(sqlite_schema, "REQUIRED_LANGUAGES", MALFORMED_LANGUAGES)

        with pytest.raises(
            sqlite3.IntegrityError, match=r"NOT NULL constraint failed: languages\.language_code"
        ):
            await run_db(initialize_database, db_path=db_path, write=True)

        tables = await run_db(
            lambda conn: conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall(),
            db_path=db_path,
        )
        assert tables == []
