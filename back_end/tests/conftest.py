# tests/conftest.py
"""Pytest configuration for USFM parser tests."""

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
import pytest_asyncio

# Add the back_end directory to Python path for imports
# This allows imports like `from utils.usfm_parser import ...`
backend_dir = Path(__file__).parent.parent
if str(backend_dir) not in sys.path:
    sys.path.insert(0, str(backend_dir))

from db_connector import sqlite_connection
from db_connector.auth_probe import AuthEnforcementError, verify_auth_enforced
from db_connector.connection import MongoDBConnector
from db_connector.sqlite_connection import run_db
from db_connector.sqlite_schema import init_schema
from shared.logging_setup import install_logging

install_logging()


@pytest.fixture(scope="session", autouse=True)
def _ensure_mongod():
    """Start bundled mongod on port 27019 if not already running."""

    def _port_open():
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(1)
            s.connect(("127.0.0.1", 27019))
            s.close()
            return True
        except OSError:
            return False

    proc = None
    if not _port_open():
        mongod_name = "mongod.exe" if sys.platform == "win32" else "mongod"
        mongod_bin = Path.home() / ".nlm" / "bin" / mongod_name
        if not mongod_bin.exists():
            pytest.fail(f"Bundled mongod not found at {mongod_bin}. Run the download script first.")

        db_path = Path.home() / ".nlm" / "db"
        db_path.mkdir(parents=True, exist_ok=True)
        (db_path / "WiredTiger.lock").unlink(missing_ok=True)
        (db_path / "mongod.lock").unlink(missing_ok=True)

        proc = subprocess.Popen(
            [
                str(mongod_bin),
                "--port",
                "27019",
                "--dbpath",
                str(db_path),
                "--bind_ip",
                "127.0.0.1",
                "--auth",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env={**os.environ, "GLIBC_TUNABLES": "glibc.pthread.rseq=0"}
            if sys.platform == "linux"
            else {**os.environ},
        )

        # Poll until port opens or process dies
        for _ in range(30):
            if proc.poll() is not None:
                break
            if _port_open():
                break
            time.sleep(1)
        else:
            pytest.fail("mongod failed to start within 30s.")

        if not _port_open():
            pytest.fail(f"mongod exited early (code {proc.returncode}).")

        # TCP port is open but WiredTiger may still be initializing.
        # Give mongod a moment to finish internal startup before tests connect.
        time.sleep(1)

    # Runs on both branches: a hand-started or Electron-started mongod that
    # skipped the spawn above must be enforcing auth too, or the whole suite
    # would silently run against a downgraded database.
    try:
        verify_auth_enforced()
    except AuthEnforcementError as e:
        pytest.fail(str(e))

    yield

    # Teardown: only if we spawned it.
    if proc is not None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


@pytest_asyncio.fixture
async def sqlite_db(tmp_path, monkeypatch):
    """
    Give the test a fresh SQLite file with the schema built, and return its Path.

    For tests of code that calls ``run_db`` without a ``db_path``: the default
    database location is redirected to the returned file, so that code never
    touches ``~/.nlm/data/``. ``sqlite_connection._default_db_path`` is patched
    rather than ``Path.home``, because ``Path.home`` also locates the MongoDB
    credentials file and the bundled mongod binary.

    The file is built with ``init_schema`` only, so tables are empty (no English
    row); a test that needs it calls ``run_db(seed_required_data, write=True)``.

    Mongo is made unreachable for the duration of the test, so code that still
    uses it fails loudly instead of silently reading or writing the developer's
    real database:
    - ``MongoDBConnector.connect`` raises ``AssertionError``.
    - The two lazily created, module-level connectors (``_global_connector`` and
      the MCP server's ``_db``) are cleared. Otherwise a connector left over from
      an earlier test would be returned without ``connect`` ever being called.
      monkeypatch restores them afterwards.

    A test that genuinely needs both databases must undo these patches itself,
    and must not also request a Mongo fixture such as ``connected_db``: whether
    that fixture runs before or after the ``connect`` patch depends on fixture
    order.
    """
    db_path = tmp_path / ".nlm" / "data" / "nlm.sqlite3"
    monkeypatch.setattr(sqlite_connection, "_default_db_path", lambda: db_path)
    # Safety interlock: if the redirect stops working (e.g. the function is
    # renamed or looked up differently), fail here, before anything can create
    # or open a database in the real home directory.
    assert sqlite_connection._default_db_path() == db_path

    async def refuse_mongo(self):
        raise AssertionError("test touched Mongo through MongoDBConnector.connect")

    monkeypatch.setattr(MongoDBConnector, "connect", refuse_mongo)
    # String targets: the MCP server module is imported only when this fixture runs.
    monkeypatch.setattr("db_connector.connection._global_connector", None)
    monkeypatch.setattr("mcp_server.server._db", None)

    # Explicit path, so building the schema never depends on the redirect.
    await run_db(init_schema, db_path, write=True)
    return db_path
